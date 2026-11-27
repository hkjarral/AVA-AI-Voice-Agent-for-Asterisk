"""Exercise the same unprivileged conversion process the Admin starts for an upload."""
import asyncio
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from services import knowledge_convert as convert


def zip_bytes(members):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return stream.getvalue()


def namespaced_docx():
    """A synthetic Word table with OPC content types and document relationships."""
    word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006/relationships"
    types = "http://schemas.openxmlformats.org/package/2006/content-types"
    declaration = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    document = declaration + f'''<w:document xmlns:w="{word}" xmlns:r="{office}"><w:body>
        <w:p><w:r><w:t>Fixture document</w:t></w:r></w:p>
        <w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr>
        <w:tblGrid><w:gridCol w:w="2400"/></w:tblGrid><w:tr><w:tc>
        <w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr>
        <w:p><w:r><w:t>Value</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        <w:sectPr><w:pgSz w:w="12240" w:h="15840"/>
        <w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>
        </w:sectPr></w:body></w:document>'''
    return zip_bytes({
        "[Content_Types].xml": declaration + f'''<Types xmlns="{types}">
            <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
            <Default Extension="xml" ContentType="application/xml"/>
            <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
            </Types>''',
        "_rels/.rels": declaration + f'<Relationships xmlns="{package}"><Relationship Id="rId1" Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": document,
        "word/_rels/document.xml.rels": declaration + f'<Relationships xmlns="{package}"/>',
    })


def pdf(lines, grid=False):
    commands = [f"BT /F1 12 Tf {x} {y} Td ({s}) Tj ET" for x, y, s in lines]
    if grid:
        for x in (10, 110, 210):
            commands.append(f"{x} 210 m {x} 250 l S")
        for y in (210, 230, 250):
            commands.append(f"10 {y} m 210 {y} l S")
    content = "\n".join(commands).encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    start = len(output)
    output.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        output.extend(b"%010d 00000 n \n" % offset)
    return bytes(output) + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % start


class UploadFixture:
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / "upload"

    async def preview(self, content):
        self.path.write_bytes(content)
        result = await convert.convert(self.path)
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        return result


class ConversionTests(UploadFixture, unittest.IsolatedAsyncioTestCase):
    async def test_refuses_symbolic_links_and_nonregular_input(self):
        target = self.directory / "outside"
        target.write_text("never preview this")
        self.path.symlink_to(target)
        self.assertEqual((await convert.convert(self.path)).status, "refused")
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertEqual((await asyncio.wait_for(convert.convert(self.path), 2)).status, "refused")

    async def test_size_limit_counts_actual_input(self):
        with self.path.open("wb") as stream:
            stream.truncate(20 * 1024**2 + 1)
        result = await convert.convert(self.path)
        self.assertIn("20 MiB", result.refusal)
        self.assertEqual(result.markdown, "")

    @unittest.skipIf(sys.platform == "linux", "Linux uses the confined parser")
    async def test_no_unconfined_fallback(self):
        result = await self.preview(b"Ordinary UTF-8 text")
        self.assertEqual(result.status, "refused")
        self.assertIn("Linux", result.refusal)


@unittest.skipUnless(sys.platform == "linux", "Successful conversion requires packaged Linux confinement")
class PackagedConversionTests(UploadFixture, unittest.IsolatedAsyncioTestCase):
    async def test_text_markdown_and_csv(self):
        for content, kind, needle in [(b"# Schedule\nWeekdays", "markdown", "Weekdays"),
                                      (b"Normal price list", "text", "Normal price"),
                                      (b'Product,Fee\n"Tea, green",2.50\n', "csv", "Fee: 2.50")]:
            with self.subTest(kind=kind):
                result = await self.preview(content)
                self.assertEqual((result.kind, result.status), (kind, "ok"), result.refusal)
                self.assertIn(needle, result.markdown)
        self.assertIn("Row 2", result.markdown)

    async def test_pdf_page_rows_and_scan_refusal(self):
        for table in (False, True):
            content = pdf([(15,235,"Product"),(115,235,"Price"),(15,215,"Tea and biscuits"),(115,215,"2.50")], table)
            result = await self.preview(content)
            self.assertEqual(result.status, "ok", result.refusal)
            self.assertIn("Page 1", result.markdown)
            self.assertIn("Tea and biscuits", result.markdown)
            if table:
                self.assertTrue(any("table" in s.lower() for s in result.warnings))
                self.assertTrue(any("Tea and biscuits" in line and "2.50" in line for line in result.markdown.splitlines()))
        self.assertIn("text", (await self.preview(pdf([]))).refusal.lower())

    async def test_docx_table_detection(self):
        namespace = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
        cell = "<w:tc><w:p><w:r><w:t>Value</w:t></w:r></w:p></w:tc>"
        content = f'<w:document xmlns:w="{namespace}"><w:body><w:tbl><w:tr>{cell}</w:tr></w:tbl></w:body></w:document>'
        doc = zip_bytes({"word/document.xml": content, "[Content_Types].xml":
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'})
        result = await self.preview(doc)
        self.assertEqual(result.status, "ok", result.refusal)
        self.assertIn("Value", result.markdown)
        self.assertTrue(any("table" in w.lower() for w in result.warnings))

    async def test_docx_namespace_with_complete_opc_package(self):
        doc = namespaced_docx()
        result = await self.preview(doc)
        self.assertEqual((result.kind, result.status), ("docx", "ok"), result.refusal)
        self.assertIn("Fixture document", result.markdown)
        self.assertIn("Value", result.markdown)
        self.assertTrue(any("table" in warning.lower() for warning in result.warnings))

    async def test_xlsx_saved_values_and_source_rows(self):
        from openpyxl import Workbook
        workbook = Workbook()
        ws = workbook.active
        ws.title = "Prices"
        ws.append(["Catalogue"])
        ws.merge_cells("A1:B1")
        ws.append(["Product", "Price"])
        ws.append(["Tea", "=2+5"])
        workbook.create_sheet("Other")
        stream = io.BytesIO()
        workbook.save(stream)
        with zipfile.ZipFile(stream) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        name = "xl/worksheets/sheet1.xml"
        members[name] = members[name].replace(b"<f>2+5</f><v></v>", b"<f>2+5</f><v>7</v>")
        result = await self.preview(zip_bytes(members))
        self.assertEqual(result.status, "ok", result.refusal)
        self.assertIn("Prices", result.markdown)
        self.assertIn("Row 3", result.markdown)
        self.assertIn("7", result.markdown)
        self.assertNotIn("2+5", result.markdown)
        warnings = " ".join(result.warnings).lower()
        for marker in ("merged", "sheet", "formula"):
            self.assertIn(marker, warnings)

    async def test_large_sheet_count_and_headerless_csv_refuse(self):
        from openpyxl import Workbook
        workbook = Workbook()
        for number in range(100):
            workbook.create_sheet(f"Prices {number}")
        stream = io.BytesIO()
        workbook.save(stream)
        self.assertIn("worksheets", (await self.preview(stream.getvalue())).refusal)
        self.assertIn("header", (await self.preview(b"12,3.50\n14,2.00")).refusal)

    async def test_broken_and_unsupported_documents(self):
        for content, reason in [(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "save as .docx"),
                                (b"%PDF-1.7\ninvalid", "PDF"), (b"MZ\x00program", "format"),
                                (zip_bytes({str(n): b"" for n in range(5001)}), "5,000"),
                                (b"One,Two\n1,2,3", "column")]:
            with self.subTest(reason=reason):
                self.assertIn(reason.lower(), (await self.preview(content)).refusal.lower())
        # Validate oversized declarations directly without materialising a large decompressed file.
        content = bytearray(zip_bytes({"word/document.xml": b"a"}))
        offset = content.index(b"PK\x01\x02") + 24
        content[offset:offset+4] = (200 * 1024**2 + 1).to_bytes(4, "little")
        self.assertIn("200 MiB", (await self.preview(bytes(content))).refusal)

    def test_worker_cannot_open_network_or_admin_files(self):
        # Run the production confinement function before a harmless access probe.
        self.path.write_text("synthetic private state")
        code = """import ctypes, os, resource, runpy, socket, sys
confine = runpy.run_path(sys.argv[1])['confine']
confine()
assert resource.getrlimit(resource.RLIMIT_AS)[1] <= 1024**3
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family)
    except PermissionError:
        continue
    raise AssertionError('network socket opened')
for mode in ('r', 'w'):
    try:
        open(sys.argv[2], mode)
    except PermissionError:
        continue
    raise AssertionError('file opened')
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", code, str(convert.WORKER), str(self.path)],
                       check=True, timeout=10)
        self.assertEqual(self.path.read_text(), "synthetic private state")

    async def test_expired_deadline_reaps_worker(self):
        with patch.object(convert, "TIMEOUT", 0.001):
            result = await self.preview(b"plain text")
        self.assertIn("time", result.refusal.lower())
