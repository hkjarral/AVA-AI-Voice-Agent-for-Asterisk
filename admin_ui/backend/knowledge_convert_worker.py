"""Single-use Linux document worker. Input is a bounded descriptor, output is a JSON preview."""
import csv
import ctypes
import errno
import io
import json
import mimetypes
import os
import platform
import re
import resource
import sys
import zipfile

MIB = 1024**2
MAX_PREVIEW = 512 * 1024  # Maximum size accepted by the note writer.


class Refusal(ValueError):
    pass


def confine():
    """Install kernel filesystem and syscall restrictions before reading the first upload byte."""
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "aarch64"}:
        raise OSError("unsupported runtime")
    # Use the bundled MIME registry. Loading host MIME associations is unnecessary.
    mimetypes.knownfiles = []
    mimetypes.init(files=[])
    resource.setrlimit(resource.RLIMIT_AS, (1024 * MIB, 1024 * MIB))
    resource.setrlimit(resource.RLIMIT_CPU, (50, 55))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    libc = ctypes.CDLL(None, use_errno=True)
    sec = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError("no_new_privs")
    # Common Linux syscall numbers on both packaged architectures.
    abi = libc.syscall(444, 0, 0, 1)
    if abi < 1:
        raise OSError("Landlock unavailable")
    access = (1 << 13) - 1  # ABI 1 covers execution, reads and creation/removal.
    if abi >= 2:
        access |= 1 << 13  # REFER
    if abi >= 3:
        access |= 1 << 14  # TRUNCATE
    rules = ctypes.c_uint64(access)
    handle = libc.syscall(444, ctypes.byref(rules), ctypes.sizeof(rules), 0)
    if handle < 0:
        raise OSError("Landlock ruleset")
    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed", ctypes.c_uint64), ("parent_fd", ctypes.c_int)]

    try:
        # Read-only interpreter/packages and OS resources. No Admin state, system
        # configuration, upload directory, other process or operator data is granted.
        import sysconfig
        roots = {sysconfig.get_path(k) for k in ("stdlib", "platstdlib", "purelib", "platlib")}
        roots.update(("/usr/lib", "/usr/share/fonts", "/usr/share/mime", "/usr/share/zoneinfo"))
        for directory in sorted(roots):
            if not os.path.isdir(directory):
                continue
            fd = os.open(directory, os.O_PATH | os.O_DIRECTORY)
            try:
                rule = PathRule((1 << 2) | (1 << 3), fd)  # READ_FILE and READ_DIR
                if libc.syscall(445, handle, 1, ctypes.byref(rule), 0) != 0:
                    raise OSError("Landlock read rule")
            finally:
                os.close(fd)
        if libc.syscall(446, handle, 0) != 0:
            raise OSError("Landlock enforcement")
    finally:
        os.close(handle)

    class Comparison(ctypes.Structure):
        _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_uint),
                    ("mask", ctypes.c_uint64), ("value", ctypes.c_uint64)]

    # Default-deny, including sockets, IPC, io_uring, spawning and execution.
    # Existing standard streams and interpreter library reads are sufficient.
    sec.seccomp_init.argtypes = [ctypes.c_uint32]
    sec.seccomp_init.restype = ctypes.c_void_p
    sec.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    sec.seccomp_load.argtypes = sec.seccomp_release.argtypes = [ctypes.c_void_p]
    sec.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    policy = sec.seccomp_init(0x00050000 | errno.EPERM)
    if not policy:
        raise OSError("seccomp policy")
    try:
        allowed = """read readv pread64 write writev close lseek fstat newfstatat stat statx lstat
        access faccessat faccessat2 readlink readlinkat getdents64 fcntl dup dup2 dup3
        mmap mprotect munmap mremap madvise brk getrandom clock_gettime gettimeofday time
        rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack futex sched_getaffinity sched_yield
        gettid getpid getppid getuid geteuid getgid getegid getcwd uname sysinfo getrusage
        getrlimit prlimit64 restart_syscall exit exit_group""".split()
        for name in allowed:
            number = sec.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and sec.seccomp_rule_add(policy, 0x7fff0000, number, 0) != 0:
                raise OSError("seccomp rule")
        # Older Landlock ABIs do not mediate truncation. Only permit read-only opens.
        sec.seccomp_rule_add_array.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(Comparison)]
        flags = os.O_ACCMODE | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        for name, argument in ((b"open", 1), (b"openat", 2)):
            number = sec.seccomp_syscall_resolve_name(name)
            condition = Comparison(argument, 7, flags, 0)  # SCMP_CMP_MASKED_EQ
            if number >= 0 and sec.seccomp_rule_add_array(policy, 0x7fff0000, number, 1, ctypes.byref(condition)) != 0:
                raise OSError("seccomp read-only open rule")
        if sec.seccomp_load(policy) != 0:
            raise OSError("seccomp enforcement")
    finally:
        sec.seccomp_release(policy)


def bounded(text):
    if len(text.encode("utf-8")) > MAX_PREVIEW:
        raise Refusal("The preview is too large. Split the document and retry.")
    if not text.strip():
        raise Refusal("No readable text was found.")
    return text


def labels(values):
    return [str(value).strip() if value is not None else "" for value in values]


def row_text(number, values, headings):
    cells = [f"{headings[i] if i < len(headings) and headings[i] else f'Column {i+1}'}: {value}"
             for i, value in enumerate(labels(values)) if value]
    return f"Row {number} — " + " | ".join(cells)


def convert_text(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise Refusal("Unsupported file format. Upload a supported document or UTF-8 text.") from None
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text):
        raise Refusal("Unsupported binary format. Upload a supported document or UTF-8 text.")
    text = bounded(text)
    first = text.splitlines()[0]
    if "," in first and "\n" in text.strip():
        records = csv.reader(io.StringIO(text, newline=""), strict=True)
        fields = next(records)
        if len(fields) > 1:
            rows = []
            if (any(not field.strip() for field in fields) or len(set(fields)) != len(fields)
                    or all(re.fullmatch(r"[+-]?[0-9.,]+", field.strip()) for field in fields)):
                raise Refusal("CSV requires a header row with a name for every column.")
            for index, row in enumerate(records, 2):
                if not row:
                    continue
                if len(row) != len(fields):
                    raise Refusal("CSV rows must have the same column count as the header.")
                rows.append(row_text(index, row, fields))
            return "csv", bounded("\n".join(rows)), []
    kind = "markdown" if re.search(r"(?m)^#{1,6} |^[-*] |^\x60{3}|\[.+?\]\(.+?\)", text) else "text"
    return kind, text, []


def convert_pdf(data):
    import pdfplumber
    pages = []
    tables = False
    count = 0
    with pdfplumber.PDF(io.BytesIO(data)) as document:
        for number, page in enumerate(document.pages, 1):
            text = page.extract_text() or ""
            count += len(text.strip())
            section = [f"## Page {number}", text]
            for table in page.extract_tables():
                if len(table) > 1:
                    tables = True
                    for i, cells in enumerate(table[1:], 2):
                        section.append(row_text(i, cells, labels(table[0])))
            pages.append("\n".join(section))
            page.close()
        if not pages or count < 20 * len(pages):
            raise Refusal("Too little text could be read. Upload a text PDF or transcribe the scan.")
    return "pdf", bounded("\n\n".join(pages)), ["Review the PDF table rows and their source pages."] if tables else []


def convert_sheet(data):
    from openpyxl import load_workbook
    from defusedxml import ElementTree as ET
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    sections = []
    warnings = []
    try:
        if len(workbook.worksheets) > 100:
            raise Refusal("Too many worksheets. Split the workbook into smaller files.")
        if len(workbook.worksheets) > 1:
            warnings.append("Review each sheet in this workbook.")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for sheet in workbook.worksheets:
                with archive.open(name=sheet._worksheet_path, mode="r") as xml:
                    for _, node in ET.iterparse(xml, events=("end",)):
                        tag = node.tag.rsplit("}", 1)[-1]
                        warning = {"mergeCell": "Merged headings may span columns; check the sheet preview.",
                                   "f": "Formula cells show their saved values. A missing saved value is blank."}.get(tag)
                        if warning and warning not in warnings:
                            warnings.append(warning)
                        node.clear()
                section = [f"## Sheet {sheet.title}"]
                headings = []
                sheet.reset_dimensions()
                for number, row in enumerate(sheet.values, 1):
                    if len(row) > 1024 or number > 50000:
                        raise Refusal("Worksheet is too large. Split the sheet and retry.")
                    values = labels(row)
                    if not any(values):
                        continue
                    section.append(row_text(number, values, headings))
                    if not headings and sum(bool(v) for v in values) > 1:
                        headings = values
                sections.append("\n".join(section))
    finally:
        workbook.close()
    return "xlsx", bounded("\n\n".join(sections)), warnings


def convert_document(data):
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise Refusal("Old Word format: save as .docx and upload again.")
    if data.startswith(b"%PDF-"):
        try:
            return convert_pdf(data)
        except Refusal:
            raise
        except Exception:
            raise Refusal("PDF could not be read. Re-export it as a text PDF.") from None
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 5000:
                raise Refusal("Archive exceeds 5,000 entries.")
            if sum(entry.file_size for entry in entries) > 200*MIB:
                raise Refusal("Archive exceeds 200 MiB when unpacked.")
            names = set(archive.namelist())
            if len(names) != len(entries) or "[Content_Types].xml" not in names:
                raise Refusal("Unsupported or damaged Office format.")
            if "word/document.xml" in names:
                from defusedxml import ElementTree as ET
                from markitdown import StreamInfo
                from markitdown.converters import DocxConverter
                with archive.open(name="word/document.xml", mode="r") as doc:
                    tables = any(e.tag == "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tbl"
                                 for _, e in ET.iterparse(doc, events=("start",)))
                text = DocxConverter().convert(io.BytesIO(data), StreamInfo(extension=".docx")).text_content
                return "docx", bounded(text), ["Review the Word tables."] if tables else []
            if "xl/workbook.xml" in names:
                return convert_sheet(data)
        raise Refusal("Unsupported archive format. Upload DOCX or XLSX.")
    return convert_text(data)


def main():
    checking = sys.argv[1:] == ["--check"]
    try:
        confine()
    except Exception:
        if checking:
            return 2
        print(json.dumps({"status":"refused","kind":"isolation_unavailable"}))
        return
    if checking:
        return 0
    try:
        data = sys.stdin.buffer.read(20*MIB + 1)
        if len(data) > 20*MIB:
            raise Refusal("Upload a file of 20 MiB or less.")
        kind, markdown, warnings = convert_document(data)
        result = dict(status="ok", kind=kind, markdown=markdown, warnings=warnings)
    except Refusal as exc:
        result = dict(status="refused", refusal=str(exc))
    except Exception:
        result = dict(status="refused", refusal="The document could not be read. Re-export it and try again.")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
