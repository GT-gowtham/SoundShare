"""Pack a folder into an .msix package (no Windows SDK needed).

Writes the documented APPX/MSIX layout:
  payload files (deflated in independent 64 KB blocks)
  AppxManifest.xml
  AppxBlockMap.xml      SHA-256 of every 64 KB block of every file
  [Content_Types].xml   OPC content types

Usage: python pack_msix.py <layout folder with AppxManifest.xml> <out.msix>
The Microsoft Store signs the package on upload; to install it locally it must be signed first.
"""
import base64
import hashlib
import os
import struct
import sys
import time
import zlib
from urllib.parse import quote
from xml.sax.saxutils import escape

BLOCK = 64 * 1024
SPECIAL = ("AppxManifest.xml", "AppxBlockMap.xml", "[Content_Types].xml")


def dos_time(t=None):
    lt = time.localtime(t or time.time())
    return ((lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2),
            ((lt.tm_year - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday)


class Writer:
    def __init__(self, path):
        self.f = open(path, "wb")
        self.entries = []  # (zipname, crc, csize, usize, offset, method)
        self.tm, self.dt = dos_time()

    def _header(self, name, crc, csize, usize, method):
        n = name.encode("utf-8")
        return struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0x0800 if not n.isascii() else 0,
                           method, self.tm, self.dt, crc, csize, usize, len(n), 0) + n

    def add(self, zipname, data, compress=True):
        """Returns (lfh_size, [(sha256_b64, compressed_block_size_or_None), ...])."""
        blocks, chunks, crc = [], [], 0
        if compress and data:
            co = zlib.compressobj(6, zlib.DEFLATED, -15)
            for i in range(0, len(data), BLOCK):
                part = data[i:i + BLOCK]
                last = i + BLOCK >= len(data)
                out = co.compress(part) + co.flush(zlib.Z_FINISH if last else zlib.Z_FULL_FLUSH)
                chunks.append(out)
                blocks.append((base64.b64encode(hashlib.sha256(part).digest()).decode(), len(out)))
            method = 8
        else:
            chunks = [data]
            for i in range(0, len(data), BLOCK):
                blocks.append((base64.b64encode(hashlib.sha256(data[i:i + BLOCK]).digest()).decode(), None))
            method = 0
        crc = zlib.crc32(data) & 0xFFFFFFFF
        comp = b"".join(chunks)
        if len(comp) >= 0xFFFFFFFF or len(data) >= 0xFFFFFFFF:
            raise ValueError(f"{zipname}: files over 4 GB are not supported")
        hdr = self._header(zipname, crc, len(comp), len(data), method)
        offset = self.f.tell()
        self.f.write(hdr)
        self.f.write(comp)
        self.entries.append((zipname, crc, len(comp), len(data), offset, method))
        return len(hdr), blocks

    def close(self):
        start = self.f.tell()
        for name, crc, csize, usize, offset, method in self.entries:
            n = name.encode("utf-8")
            self.f.write(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20,
                                     0x0800 if not n.isascii() else 0, method, self.tm, self.dt,
                                     crc, csize, usize, len(n), 0, 0, 0, 0, 0, offset) + n)
        size = self.f.tell() - start
        self.f.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(self.entries),
                                 len(self.entries), size, start, 0))
        self.f.close()


def part_name(rel):
    # OPC part names are percent-encoded URIs with forward slashes
    return quote(rel.replace("\\", "/"), safe="/-._~!$&'()*+,;=:@")


def main(layout, out):
    files = []
    for root, _, names in os.walk(layout):
        for n in sorted(names):
            rel = os.path.relpath(os.path.join(root, n), layout).replace("/", "\\")
            if rel not in SPECIAL:
                files.append(rel)
    files.sort(key=str.lower)
    files.append("AppxManifest.xml")

    w = Writer(out)
    entries, exts, no_ext = [], set(), []
    for rel in files:
        with open(os.path.join(layout, rel), "rb") as fh:
            data = fh.read()
        lfh, blocks = w.add(part_name(rel), data)
        entries.append((rel, len(data), lfh, blocks))
        ext = os.path.splitext(rel)[1][1:].lower()
        if ext:
            exts.add(ext)
        elif rel != "AppxManifest.xml":
            no_ext.append(rel)

    bm = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<BlockMap xmlns="http://schemas.microsoft.com/appx/2010/blockmap" '
          'HashMethod="http://www.w3.org/2001/04/xmlenc#sha256">']
    for rel, size, lfh, blocks in entries:
        bm.append(f'<File Name="{escape(rel)}" Size="{size}" LfhSize="{lfh}">')
        for h, csize in blocks:
            bm.append(f'<Block Hash="{h}"/>' if csize is None else f'<Block Hash="{h}" Size="{csize}"/>')
        bm.append("</File>")
    bm.append("</BlockMap>")
    w.add("AppxBlockMap.xml", "\n".join(bm).encode("utf-8"))

    mime = {"xml": "application/xml", "png": "image/png", "exe": "application/x-msdownload",
            "dll": "application/x-msdownload", "json": "application/json", "txt": "text/plain",
            "ico": "image/vnd.microsoft.icon", "ttf": "application/x-font-ttf", "otf": "font/otf",
            "zip": "application/x-zip-compressed", "md": "text/markdown"}
    ct = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">']
    for e in sorted(exts):
        ct.append(f'<Default Extension="{escape(e)}" ContentType="{mime.get(e, "application/octet-stream")}"/>')
    for rel in no_ext:
        ct.append(f'<Override PartName="/{escape(part_name(rel))}" ContentType="application/octet-stream"/>')
    ct.append('<Override PartName="/AppxManifest.xml" ContentType="application/vnd.ms-appx.manifest+xml"/>')
    ct.append('<Override PartName="/AppxBlockMap.xml" ContentType="application/vnd.ms-appx.blockmap+xml"/>')
    ct.append("</Types>")
    w.add("[Content_Types].xml", "\n".join(ct).encode("utf-8"))
    w.close()
    print(f"packed {len(files)} files -> {out} ({os.path.getsize(out) / 1e6:.1f} MB)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
