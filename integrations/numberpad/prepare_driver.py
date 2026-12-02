"""Prepare one pinned, private, offline candidate; never load or run the driver.

CLI: python3 -B -m integrations.numberpad.prepare_driver --license LICENSE.md
--license is required; --source is optional. Both are read paths. No deployment
or output-path option. Linux renameat2(RENAME_NOREPLACE) is required to publish.
"""

import argparse
import ast
import copy
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import sys


PROJECT_ROOT = Path(__file__).absolute().parents[2]
DEFAULT_SOURCE = Path("/usr/share/asus-numberpad-driver/numberpad.py")

UPSTREAM_COMMIT = "0f3a17beb3f96a24fb5b4b56005d0b7d8313f3b2"
SOURCE_SHA256 = "c0c368decc84af0e2209a45baaab9295b5c20d2f2eff23ca3fa8a3fc1557237f"
LICENSE_SHA256 = "8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643"
FUNCTION_SHAPES = {
    "send_value_to_touchpad_via_i2c": "53acbc162b3846f627307d2779cae2de454f19d8d3fcaf790fc3fe7ae69680bc",
    "activate_numpad": "9fc96cb12bd000a1ff09fc7e40d04eaf001ac283e8d47329c4462f82efe8e1cd",
    "cancel_idle_numpad": "f8fc96a4438d9776a7729ca4d676479df8dd467c0d01c755171633ba27e00f62",
}
MAX_SOURCE_BYTES = 128 * 1024
MAX_LICENSE_BYTES = 32 * 1024
OUTPUT_NAME = "numberpad-driver-candidate"
OUTPUT_FILES = ("numberpad.py", "LICENSE.md", "NOTICE.txt", "provenance.json")
LOOKUP_ERRORS = "(NameError, LookupError, TypeError, ValueError)"
OPTIONAL_VALUE = "_candidate_optional_brightness"


class PreparationError(Exception):
    """Identity, shape, input, or safe-publication validation failed."""


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _shape_sha256(function):
    """Keep 3.11 pins across reviewed 3.12/3.13 AST serialization changes."""
    fields = ("name", "args", "body", "decorator_list", "returns", "type_comment")
    if type(function) is not ast.FunctionDef or function._fields not in (
        fields, fields + ("type_params",),
    ):
        raise PreparationError("unreviewed function AST shape fields")
    normalized = copy.copy(function)
    if "type_params" in function._fields:
        if type(function.type_params) is not list or function.type_params:
            raise PreparationError("only reviewed empty type_params are supported")
        normalized._fields = fields
    # 3.13 also omits empty lists by default. Retain them so every other field
    # still participates in the original 3.11 hash; do not normalize other data.
    options = {"show_empty": True} if sys.version_info >= (3, 13) else {}
    return _sha256(ast.dump(normalized, **options).encode())


def _statement(text):
    return ast.parse(text).body[0]


def _validate_brightness(name):
    # Conversion/range checking happens before I/O, never around a transport call.
    return _statement(
        f"if not 0 <= int({name}, 16) <= 255:\n"
        "    raise ValueError('brightness must be a hexadecimal byte')"
    )


def _assignment_from_send(statement, name):
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())],
                      value=copy.deepcopy(statement.value.args[0]))


def transform(source):
    """Validate pinned AST shapes and replace only three function source spans.

    This is syntax manipulation, not execution. Input identity is enforced by
    prepare(); this helper also permits independent synthetic-fixture testing.
    """
    text = source.decode("utf-8")
    tree = ast.parse(text)
    functions = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in FUNCTION_SHAPES:
            if node not in tree.body or node.name in functions:
                raise PreparationError("expected unique top-level function definitions")
            functions[node.name] = node
    if functions.keys() != FUNCTION_SHAPES.keys():
        raise PreparationError("missing expected function definitions")
    for name, node in functions.items():
        if _shape_sha256(node) != FUNCTION_SHAPES[name]:
            raise PreparationError(f"unexpected AST shape: {name}")
        if any(isinstance(child, ast.Name) and child.id == OPTIONAL_VALUE
               for child in ast.walk(node)):
            raise PreparationError("candidate local name already used in AST shape")

    changed = copy.deepcopy(functions)
    transport = changed["send_value_to_touchpad_via_i2c"]
    transport.body[1].handlers[0].body.append(ast.Raise())

    idle = changed["cancel_idle_numpad"]
    lookup = idle.body[1]
    send = lookup.body.pop()
    lookup.body.append(_validate_brightness("brightness_value"))
    lookup.handlers[0].type = ast.parse(LOOKUP_ERRORS, mode="eval").body
    lookup.handlers[0].body = [_statement("brightness_value = '0x01'")]
    idle.body.insert(2, send)

    activate = changed["activate_numpad"]
    select = activate.body[4]
    choice = select.body[0]
    choice.body[0] = _assignment_from_send(choice.body[0], OPTIONAL_VALUE)
    # An explicit configured default is not an optional indexed lookup: invalid
    # values must abort before unlock/enable, not be swallowed or sent to I/O.
    choice.body.append(_validate_brightness(OPTIONAL_VALUE))
    optional_lookup = choice.orelse[0]
    available = optional_lookup.body[0]
    available.body[0] = _assignment_from_send(available.body[0], OPTIONAL_VALUE)
    available.body.append(_validate_brightness(OPTIONAL_VALUE))
    # Do not let an invalid value survive assignment when validation fails.
    optional_lookup.handlers[0].type = ast.parse(LOOKUP_ERRORS, mode="eval").body
    optional_lookup.handlers[0].body = [_statement(f"{OPTIONAL_VALUE} = None")]
    send_optional = _statement(
        f"if {OPTIONAL_VALUE} is not None:\n"
        f"    send_value_to_touchpad_via_i2c({OPTIONAL_VALUE})"
    )
    # Preserve pointer setup, unlock/enable order and config success placement.
    activate.body = [*activate.body[:2], _statement(f"{OPTIONAL_VALUE} = None"),
                     select, *activate.body[2:4], send_optional, *activate.body[5:]]

    lines = text.splitlines(keepends=True)
    for name, original in sorted(functions.items(), key=lambda item: item[1].lineno, reverse=True):
        replacement = ast.unparse(ast.fix_missing_locations(changed[name])) + "\n"
        lines[original.lineno - 1:original.end_lineno] = [replacement]
    candidate = "".join(lines).encode("utf-8")
    candidate_tree = ast.parse(candidate)
    expected_tree = copy.deepcopy(tree)
    expected_tree.body = [changed[node.name] if isinstance(node, ast.FunctionDef)
                          and node.name in changed else node for node in expected_tree.body]
    if ast.dump(candidate_tree) != ast.dump(expected_tree):
        raise PreparationError("candidate changed AST outside the three replacements")
    # Compile in memory only: no imports, execution, py_compile or bytecode files.
    compile(candidate, "<offline numberpad candidate>", "exec")
    return candidate


def _read_bounded(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise PreparationError(f"input must be a bounded regular file: {path}")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PreparationError(f"input too large: {path}")
    return data


def _read_pinned(path, limit, expected):
    data = _read_bounded(path, limit)
    if _sha256(data) != expected:
        raise PreparationError(f"SHA-256 identity mismatch: {path}")
    return data


def _open_directory(path):
    """Walk every absolute ancestor without following directory symlinks."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise PreparationError("output parent must be an absolute, fixed project path")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _write_file(directory_fd, name, data):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory_fd)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _publish(parent_fd, staging_name):
    # Plain os.rename can replace a racing empty directory. Never fall back to it.
    library = ctypes.CDLL(None, use_errno=True)
    try:
        rename = library.renameat2
    except AttributeError as error:
        raise PreparationError("atomic no-replace renameat2 is unavailable") from error
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(parent_fd, os.fsencode(staging_name), parent_fd, os.fsencode(OUTPUT_NAME), 1) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _prepare(source_path, license_path):
    source_path, license_path = Path(source_path), Path(license_path)
    source = _read_pinned(source_path, MAX_SOURCE_BYTES, SOURCE_SHA256)
    license_text = _read_pinned(license_path, MAX_LICENSE_BYTES, LICENSE_SHA256)
    candidate = transform(source)
    date = datetime.now(timezone.utc).date().isoformat()
    notice = (
        f"Modified {date}: offline rust-cli-tool candidate, NOT deployment-ready.\n"
        "Original asus-numberpad-driver source and copyright notices are retained.\n"
        "The original GPL version 2 text is included verbatim in LICENSE.md;\n"
        "the modified driver remains under the original GPL terms.\n"
        f"Upstream commit: {UPSTREAM_COMMIT}\n"
        "Changes: transport errors log and re-raise; activation selects and validates\n"
        "brightness before transport; invalid explicit defaults abort before I/O.\n"
        "Idle restoration selects its fallback before\n"
        "one transport attempt. Missing/invalid lookup errors are not I/O errors.\n"
        "Other driver races, lifecycle, NumLock and tapping behavior are unchanged.\n"
        "No hardware, service, configuration, deployment or full-module execution\n"
        "has been performed by this preparer. This is not a complete driver fix.\n"
    ).encode()
    manifest = {
        "upstream_project": "asus-linux-drivers/asus-numberpad-driver",
        "upstream_commit": UPSTREAM_COMMIT,
        "provenance_basis": "pinned source and LICENSE.md SHA-256 identities from upstream Git blobs; not a live checkout assertion",
        "source_path": str(source_path),
        "license_path": str(license_path),
        "source_sha256": _sha256(source),
        "candidate_sha256": _sha256(candidate),
        "license_sha256": _sha256(license_text),
        "modified_functions": sorted(FUNCTION_SHAPES),
        "change_date_utc": date,
        "deployment_ready": False,
    }
    # Prominent GPL change notice in the modified file itself, not just a sidecar.
    header = f"# Modified {date} by rust-cli-tool: see NOTICE.txt; NOT deployment-ready.\n"
    # Keep the original shebang and encoding declaration at their original lines.
    lines = candidate.splitlines(keepends=True)
    prefix = 0
    for line in lines[:2]:
        if not line.strip() or line.startswith(b"#"):
            prefix += 1
        else:
            break
    lines.insert(prefix, header.encode())
    with_notice = b"".join(lines)
    if ast.dump(ast.parse(with_notice)) != ast.dump(ast.parse(candidate)):
        raise PreparationError("change notice altered candidate AST")
    candidate = with_notice
    compile(candidate, "<offline numberpad candidate with notice>", "exec")
    manifest["candidate_sha256"] = _sha256(candidate)
    files = dict(zip(OUTPUT_FILES, (candidate, license_text, notice,
                                   (json.dumps(manifest, indent=2) + "\n").encode())))
    root_fd = _open_directory(PROJECT_ROOT)
    try:
        try:
            os.mkdir(".private", mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        parent_fd = os.open(".private", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
    finally:
        os.close(root_fd)
    staging_name = ".numberpad-driver-candidate-" + secrets.token_hex(12)
    stage_fd = None
    staged = False
    try:
        try:
            os.stat(OUTPUT_NAME, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise PreparationError("fixed candidate output already exists; refusing overwrite")
        os.mkdir(staging_name, mode=0o700, dir_fd=parent_fd)
        staged = True
        stage_fd = os.open(staging_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        for name, data in files.items():
            _write_file(stage_fd, name, data)
        os.fsync(stage_fd)
        # Refuse a replaced/redirected output parent before publication.
        check_fd = _open_directory(PROJECT_ROOT / ".private")
        try:
            before, current = os.fstat(parent_fd), os.fstat(check_fd)
            if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino):
                raise PreparationError("output parent changed during preparation")
        finally:
            os.close(check_fd)
        _publish(parent_fd, staging_name)
        staged = False
    finally:
        if staged:
            if stage_fd is not None:
                for name in OUTPUT_FILES:
                    try:
                        os.unlink(name, dir_fd=stage_fd)
                    except FileNotFoundError:
                        pass
            os.rmdir(staging_name, dir_fd=parent_fd)
        if stage_fd is not None:
            os.close(stage_fd)
        os.close(parent_fd)
    return PROJECT_ROOT / ".private" / OUTPUT_NAME


def prepare(source_path, license_path):
    """Read pinned files and atomically publish a fresh fixed private candidate.

    Both input paths must be explicit. Reads are bounded and read-only. Existing outputs and
    symlinked output ancestors are rejected, never overwritten or followed.
    """
    try:
        return _prepare(source_path, license_path)
    except (OSError, SyntaxError, UnicodeError, ValueError) as error:
        raise PreparationError(f"offline candidate preparation refused: {error}") from error


def main(argv=None):
    """Run offline preparation only; source and license paths are read inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--license", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = prepare(args.source, args.license)
    except PreparationError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"Prepared {output} (NOT deployment-ready; not executed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
