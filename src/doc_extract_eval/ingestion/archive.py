"""ZIP container access under hard bounds (SPEC §3; §4.1 steps 1-2).

The central directory is parsed here instead of by `zipfile`, for two reasons.
The member-count limit applies while the directory is read, so a forged
directory cannot allocate millions of entries first. And members are inflated
from their raw deflate streams, so the byte counters see what a stream really
produces: `zipfile.ZipExtFile` stops at the declared size, which would turn a
header that understates a bomb into a CRC error instead of tripping the
streaming cap. Every member that is read is checked against its declared size
and CRC-32 at the end of its stream.
"""

from __future__ import annotations

import os
import struct
import time
import zlib
from dataclasses import dataclass
from typing import BinaryIO

from .errors import (
    CompressionRatioError,
    CorruptZipError,
    DecompressedLimitError,
    DocumentLimitError,
    LegacyOrEncryptedError,
    MalformedPackageError,
    MemberLimitError,
    MissingPartError,
    NotZipError,
    UnsupportedWorkbookError,
    WallClockLimitError,
)
from .limits import IngestionLimits

CFB_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06")
CHUNK = 64 * 1024

_EOCD = struct.Struct("<4s4H2LH")  # end of central directory record
_EOCD64_LOCATOR = struct.Struct("<4sLQL")
_EOCD64 = struct.Struct("<4sQ2H2L4Q")
_CENTRAL = struct.Struct("<4s6H3L5H2L")  # central directory file header
_LOCAL = struct.Struct("<4s5H3L2H")  # local file header
_ZIP64_EXTRA = 0x0001
_U32 = 0xFFFFFFFF
_ENCRYPTED = 0x0001 | 0x0040  # traditional and strong encryption flags
_UTF8_NAME = 0x0800
STORED, DEFLATED = 0, 8


class Budget:
    """The inflated-byte total and wall-clock deadline shared by every part of one package."""

    def __init__(self, limits: IngestionLimits) -> None:
        self.limits = limits
        self.inflated = 0
        self.deadline = time.monotonic() + float(limits.wall_clock_budget_s)

    def check_clock(self) -> None:
        if time.monotonic() > self.deadline:
            budget = self.limits.wall_clock_budget_s
            raise WallClockLimitError(
                f"ingestion exceeded its wall-clock budget of {budget} s",
                limit_s=str(budget),
            )


@dataclass(frozen=True, slots=True)
class Member:
    name: str
    flags: int
    method: int
    crc: int
    compressed_size: int
    size: int  # declared uncompressed size
    offset: int  # of the local file header


def _end_record(source: BinaryIO, size: int) -> tuple[int, int, int]:
    """(declared entry count, directory size, directory offset), following ZIP64 when flagged."""
    tail_size = min(size, _EOCD.size + 0xFFFF)
    source.seek(size - tail_size)
    tail = source.read(tail_size)
    # Walk backward across PK\x05\x06 signatures verifying EOCD comment length to ignore fake
    # signatures inside a ZIP archive comment.
    at = -1
    search_end = len(tail)
    while search_end >= _EOCD.size:
        pos = tail.rfind(b"PK\x05\x06", 0, search_end)
        if pos < 0:
            break
        if pos + _EOCD.size <= len(tail):
            comment_len = _EOCD.unpack_from(tail, pos)[7]
            if pos + _EOCD.size + comment_len == len(tail):
                at = pos
                break
        search_end = pos
    if at < 0:
        raise CorruptZipError("no end-of-central-directory record", reason="eocd_missing")
    _, disk, cd_disk, _, entries, cd_size, cd_offset, _ = _EOCD.unpack_from(tail, at)
    if disk or cd_disk:
        raise CorruptZipError("multi-disk archives are not supported", reason="multi_disk")
    if entries == 0xFFFF or _U32 in (cd_size, cd_offset):
        locator_at = size - tail_size + at - _EOCD64_LOCATOR.size
        if locator_at < 0:
            raise CorruptZipError("ZIP64 locator missing", reason="zip64_locator")
        source.seek(locator_at)
        locator = source.read(_EOCD64_LOCATOR.size)
        signature, _, record_at, _ = _EOCD64_LOCATOR.unpack(locator)
        if signature != b"PK\x06\x07" or record_at + _EOCD64.size > size:
            raise CorruptZipError("ZIP64 locator is invalid", reason="zip64_locator")
        source.seek(record_at)
        record = _EOCD64.unpack(source.read(_EOCD64.size))
        if record[0] != b"PK\x06\x06":
            raise CorruptZipError("ZIP64 end record is invalid", reason="zip64_record")
        entries, cd_size, cd_offset = record[7], record[8], record[9]
    if cd_offset + cd_size > size:
        raise CorruptZipError("central directory lies outside the file", reason="cd_bounds")
    return entries, cd_size, cd_offset


def _zip64_fields(extra: bytes, size: int, compressed: int, offset: int) -> tuple[int, int, int]:
    at = 0
    while at + 4 <= len(extra):
        tag, length = struct.unpack_from("<HH", extra, at)
        if tag == _ZIP64_EXTRA:
            values = extra[at + 4 : at + 4 + length]
            needed = [size == _U32, compressed == _U32, offset == _U32]
            if len(values) < 8 * sum(needed):
                break
            read = iter(struct.unpack_from(f"<{sum(needed)}Q", values))
            size = next(read) if needed[0] else size
            compressed = next(read) if needed[1] else compressed
            offset = next(read) if needed[2] else offset
            return size, compressed, offset
        at += 4 + length
    raise CorruptZipError("ZIP64 sizes are missing", reason="zip64_extra")


def _central_directory(source: BinaryIO, size: int, max_members: int) -> list[Member]:
    entries, cd_size, cd_offset = _end_record(source, size)
    if entries > max_members:
        raise MemberLimitError(
            f"archive declares {entries} members (limit {max_members})",
            members=entries,
            limit=max_members,
        )
    members: list[Member] = []
    source.seek(cd_offset)
    at, end = cd_offset, cd_offset + cd_size
    while at < end:
        if len(members) >= max_members:
            raise MemberLimitError(
                f"archive holds more than {max_members} members",
                members=len(members) + 1,
                limit=max_members,
            )
        header = source.read(_CENTRAL.size)
        if len(header) < _CENTRAL.size or header[:4] != b"PK\x01\x02":
            raise CorruptZipError("central directory entry is invalid", reason="cd_entry")
        fields = _CENTRAL.unpack(header)
        flags, method, crc, compressed, declared = fields[3], fields[4], fields[7], *fields[8:10]
        name_len, extra_len, comment_len, offset = fields[10], fields[11], fields[12], fields[16]
        entry_end = at + _CENTRAL.size + name_len + extra_len + comment_len
        if entry_end > end:
            raise CorruptZipError("central directory entry overflows bounds", reason="cd_bounds")
        raw_name = source.read(name_len)
        extra = source.read(extra_len)
        if len(raw_name) < name_len or len(extra) < extra_len:
            raise CorruptZipError("central directory entry is truncated", reason="cd_entry")
        source.seek(comment_len, os.SEEK_CUR)
        if _U32 in (declared, compressed, offset):
            declared, compressed, offset = _zip64_fields(extra, declared, compressed, offset)
        try:
            name = raw_name.decode("utf-8" if flags & _UTF8_NAME else "cp437")
        except UnicodeDecodeError as error:
            raise CorruptZipError("member name is not valid UTF-8", reason="name") from error
        members.append(Member(name, flags, method, crc, compressed, declared, offset))
        at += _CENTRAL.size + name_len + extra_len + comment_len
    return members


def _preflight(members: list[Member], limits: IngestionLimits) -> None:
    """Ratio, then declared part size, then declared total: the first failure raises."""
    ratio = limits.max_compression_ratio
    for m in members:
        if m.size and (m.compressed_size == 0 or m.size > ratio * m.compressed_size):
            raise CompressionRatioError(
                f"{m.name}: compression ratio above {ratio}:1",
                part=m.name,
                declared_bytes=m.size,
                compressed_bytes=m.compressed_size,
                limit=ratio,
            )
    for m in members:
        if m.size > limits.max_declared_part_bytes:
            raise DecompressedLimitError(
                f"{m.name}: declared size above {limits.max_declared_part_bytes} bytes",
                part=m.name,
                declared_bytes=m.size,
                limit=limits.max_declared_part_bytes,
            )
    total = sum(m.size for m in members)
    if total > limits.max_declared_total_bytes:
        raise DecompressedLimitError(
            f"declared total above {limits.max_declared_total_bytes} bytes",
            declared_bytes=total,
            limit=limits.max_declared_total_bytes,
        )


class Archive:
    """An opened workbook container: size and magic checked, directory preflighted."""

    def __init__(self, source: BinaryIO, limits: IngestionLimits, budget: Budget) -> None:
        self.source = source
        self.budget = budget
        self.size = source.seek(0, os.SEEK_END)
        if self.size > limits.max_workbook_bytes:
            raise DocumentLimitError(
                f"workbook is larger than {limits.max_workbook_bytes} bytes",
                bytes=self.size,
                limit=limits.max_workbook_bytes,
            )
        source.seek(0)
        head = source.read(8)
        if head == CFB_MAGIC:
            raise LegacyOrEncryptedError("a CFB container: a legacy .xls or an encrypted workbook")
        if head[:4] not in ZIP_MAGICS:
            raise NotZipError("not a ZIP container")
        members = _central_directory(source, self.size, limits.max_zip_members)
        _preflight(members, limits)
        self.members: dict[str, Member] = {}
        for member in members:
            key = member.name.lower()  # OPC part names are case-insensitive
            if key in self.members:
                raise MalformedPackageError(
                    f"duplicate member {member.name!r}", part=member.name, reason="duplicate_member"
                )
            self.members[key] = member

    def has(self, part: str) -> bool:
        return part.lower() in self.members

    def open(self, part: str) -> MemberStream:
        member = self.members.get(part.lower())
        if member is None:
            raise MissingPartError(f"missing part {part}", part=part)
        self.budget.check_clock()
        return MemberStream(self, member)


class MemberStream:
    """A readable member that inflates its raw stream and counts every byte it produces."""

    def __init__(self, archive: Archive, member: Member) -> None:
        name = member.name
        if member.flags & _ENCRYPTED:
            raise LegacyOrEncryptedError(f"{name}: encrypted member", part=name)
        if member.method not in (STORED, DEFLATED):
            raise UnsupportedWorkbookError(
                f"{name}: compression method {member.method} is not supported",
                part=name,
                method=member.method,
            )
        source = archive.source
        source.seek(member.offset)
        header = source.read(_LOCAL.size)
        if len(header) < _LOCAL.size or header[:4] != b"PK\x03\x04":
            raise CorruptZipError(f"{name}: local header is invalid", part=name, reason="header")
        name_len, extra_len = _LOCAL.unpack(header)[9:11]
        self._at = member.offset + _LOCAL.size + name_len + extra_len
        if self._at + member.compressed_size > archive.size:
            raise CorruptZipError(f"{name}: data runs past the end", part=name, reason="bounds")
        self._source = source
        self._member = member
        self._budget = archive.budget
        self._left = member.compressed_size
        self._inflater = zlib.decompressobj(-15) if member.method == DEFLATED else None
        self._tail = b""
        self._size = 0
        self._crc = 0
        self._done = False

    def _raw(self, size: int) -> bytes:
        self._source.seek(self._at)
        data = self._source.read(size)
        if len(data) < size:
            raise CorruptZipError(f"{self._member.name}: truncated data", part=self._member.name)
        self._at += size
        self._left -= size
        return data

    def _count(self, data: bytes) -> bytes:
        limits = self._budget.limits
        self._size += len(data)
        self._crc = zlib.crc32(data, self._crc)
        self._budget.inflated += len(data)
        if self._size > limits.max_inflated_part_bytes:
            raise DecompressedLimitError(
                f"{self._member.name}: inflated past {limits.max_inflated_part_bytes} bytes",
                part=self._member.name,
                inflated_bytes=self._size,
                limit=limits.max_inflated_part_bytes,
            )
        if self._budget.inflated > limits.max_inflated_total_bytes:
            raise DecompressedLimitError(
                f"package inflated past {limits.max_inflated_total_bytes} bytes",
                inflated_bytes=self._budget.inflated,
                limit=limits.max_inflated_total_bytes,
            )
        self._budget.check_clock()
        return data

    def _finish(self) -> bytes:
        self._done = True
        name = self._member.name
        if self._size != self._member.size:
            raise CorruptZipError(
                f"{name}: inflated size differs from the declared size",
                part=name,
                reason="size_mismatch",
                declared_bytes=self._member.size,
                inflated_bytes=self._size,
            )
        if self._crc != self._member.crc:
            raise CorruptZipError(f"{name}: CRC-32 mismatch", part=name, reason="crc_mismatch")
        return b""

    def read(self, size: int = -1) -> bytes:
        if self._done:
            return b""
        size = CHUNK if size is None or size < 0 else max(size, 1)
        if self._inflater is None:
            if not self._left:
                return self._finish()
            return self._count(self._raw(min(size, self._left)))
        inflater = self._inflater
        while True:
            data = self._tail or (self._raw(min(CHUNK, self._left)) if self._left else b"")
            try:
                out = inflater.decompress(data, size) if data else b""
            except zlib.error as error:
                name = self._member.name
                raise CorruptZipError(f"{name}: invalid deflate data", part=name) from error
            self._tail = inflater.unconsumed_tail
            if out:
                return self._count(out)
            if inflater.eof:
                return self._finish()
            if not data:
                name = self._member.name
                raise CorruptZipError(f"{name}: deflate stream is truncated", part=name)
