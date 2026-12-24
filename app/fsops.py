"""文件写操作：只允许落在待办目录 / 输出目录 /「已完成」目录内（需求 N-5、8.1 B-D）。"""

import hashlib
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from . import config, logging_service

WRITE_ROLES = ("todo", "output", "completed")
ROLE_LABELS = {"todo": "待办目录", "output": "输出目录", "completed": "「已完成」归档目录"}


class PathError(ValueError):
    """路径越界或不可用。"""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_hash(path: Path) -> str:
    """现场指纹：目录按「相对路径 + 文件内容哈希」汇总，文件按内容哈希。

    撤销前用它比对现场，判断文件是否被用户在磁盘上改动过（需求 8.2 C-D）。
    """
    target = Path(path)
    digest = hashlib.sha256()
    if target.is_file():
        digest.update(b"file\0")
        digest.update(target.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(target).encode("ascii"))
        return digest.hexdigest()
    if not target.is_dir():
        raise PathError("目标不存在，无法计算内容指纹")
    for item in sorted(target.rglob("*")):
        if item.is_file():
            rel = item.relative_to(target).as_posix()
            digest.update(rel.encode("utf-8"))
            digest.update(b"\0")
            digest.update(sha256_file(item).encode("ascii"))
            digest.update(b"\0")
    return digest.hexdigest()


def resolve_dirs(settings: dict) -> dict[str, Path | None]:
    work_dir = (settings.get("work_dir") or "").strip()
    base = Path(work_dir).expanduser() if work_dir else None
    result: dict[str, Path | None] = {}
    for role in WRITE_ROLES:
        value = (settings.get("dirs", {}).get(role) or "").strip()
        if not value:
            result[role] = None
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            if base is None:
                result[role] = None
                continue
            path = base / path
        result[role] = Path(os.path.normpath(str(path)))
    return result


def write_roots(settings: dict) -> list[tuple[str, Path]]:
    dirs = resolve_dirs(settings)
    return [(role, dirs[role]) for role in WRITE_ROLES if dirs[role] is not None]


def is_inside(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(path), str(root)]) == str(root)
    except ValueError:
        return False


def assert_writable(path: Path, settings: dict, *, allow_root: bool = False) -> Path:
    """校验目标路径属于三处可写目录之一；不做任何隐式创建。"""
    target = Path(os.path.normpath(str(Path(path).expanduser())))
    if not target.is_absolute():
        raise PathError("路径必须是绝对路径")

    roots = write_roots(settings)
    if not roots:
        raise PathError("尚未设置工作目录，无法写入文件")

    real = Path(os.path.realpath(target))
    for role, root in roots:
        real_root = Path(os.path.realpath(root))
        if is_inside(real, real_root) or (allow_root and real == real_root):
            return target
    allowed = "、".join(str(root) for _, root in roots)
    raise PathError(f"该路径不在允许写入的范围内（仅限：{allowed}）")


def safe_child(root: Path, *parts: str) -> Path:
    """把用户输入的名字安全地拼到 root 下，拒绝跳出 root 的写法。"""
    cleaned = [p for p in parts if p]
    target = Path(root).joinpath(*cleaned)
    norm = Path(os.path.normpath(str(target)))
    if not is_inside(norm, Path(os.path.normpath(str(root)))):
        raise PathError("名称中包含非法的路径成分")
    return norm


def ensure_dir(path: Path, settings: dict, summary: str, *, logger=None) -> tuple[Path, bool]:
    """创建目录（已存在则跳过），并记日志。返回 (路径, 是否新建)。"""
    log = logger or logging_service.log_op
    target = assert_writable(path, settings, allow_root=True)
    if target.is_dir():
        return target, False
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(
            "dir_create", result="fail", summary=summary, detail={"path": str(target), "error": str(exc)}
        )
        raise PathError(f"创建目录失败：{exc}") from exc
    log(
        "dir_create",
        summary=summary,
        detail={"path": str(target)},
        undoable=True,
    )
    return target, True


def _backup_existing(path: Path, backup_dir: Path | None = None) -> Path | None:
    if not path.exists():
        return None
    target_dir = Path(backup_dir) if backup_dir else config.BACKUP_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = target_dir / f"{stamp}-{path.name}"
    counter = 1
    while backup.exists():
        backup = target_dir / f"{stamp}-{counter}-{path.name}"
        counter += 1
    shutil.copy2(path, backup)
    return backup


def write_error_message(exc: OSError) -> str:
    """把写入异常翻译成可操作的中文提示（需求 8.1 B-D）。"""
    import errno

    if isinstance(exc, PermissionError) or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
        return "没有写入权限：请检查目标目录的权限，或改用其它允许的目录"
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return "磁盘空间不足：请清理磁盘后重试"
    if getattr(exc, "errno", None) == errno.ENOENT:
        return "目标路径不存在：请检查目录设置，或重新选择工作目录"
    if getattr(exc, "errno", None) in (errno.EROFS,):
        return "目标所在磁盘为只读，无法写入"
    if getattr(exc, "errno", None) in (errno.ENAMETOOLONG,):
        return "文件名过长：请缩短标题后重试"
    return f"写入文件失败：{exc}"


def write_bytes(path: Path, data: bytes, settings: dict, summary: str) -> dict:
    """写文件；若已存在则先备份（需求 N-6），并记日志。"""
    target = assert_writable(path, settings)
    if target.is_dir():
        raise PathError("目标位置是一个目录，无法写入同名文件")
    backup = _backup_existing(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError as exc:
        logging_service.log_op(
            "file_write",
            result="fail",
            summary=summary,
            detail={"path": str(target), "error": str(exc)},
        )
        raise PathError(f"写入文件失败：{exc}") from exc
    logging_service.log_op(
        "file_write",
        summary=summary,
        detail={
            "path": str(target),
            "backup": str(backup) if backup else None,
            "sha256": sha256_file(target),
        },
        undoable=True,
    )
    return {"path": str(target), "backup": str(backup) if backup else None}


def write_bytes_atomic(
    path: Path,
    data: bytes,
    settings: dict,
    summary: str,
    *,
    backup_dir: Path | None = None,
    logger=None,
) -> dict:
    """原子写：先写到同目录临时文件，再 os.replace 覆盖目标。

    覆盖已有文件前先备份，备份位置写进日志；失败时清理临时文件并给出可操作提示。
    """
    target = assert_writable(path, settings)
    if target.is_dir():
        raise PathError("目标位置是一个目录，无法写入同名文件")
    log = logger or logging_service.log_op
    backup = _backup_existing(target, backup_dir)
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        log(
            "file_write",
            result="fail",
            summary=summary,
            detail={"path": str(target), "error": str(exc)},
        )
        raise PathError(write_error_message(exc)) from exc
    log(
        "file_write",
        summary=summary,
        detail={
            "path": str(target),
            "backup": str(backup) if backup else None,
            "bytes": len(data),
            "atomic": True,
            "sha256": sha256_file(target),
        },
        undoable=True,
    )
    return {"path": str(target), "backup": str(backup) if backup else None, "bytes": len(data)}


def move_path(
    src: Path,
    dst: Path,
    settings: dict,
    summary: str,
    action: str = "move",
    *,
    extra: dict | None = None,
    logger=None,
) -> Path:
    log = logger or logging_service.log_op
    source = assert_writable(src, settings)
    target = assert_writable(dst, settings)
    if not source.exists():
        raise PathError("原位置已不存在，可能已被移动或删除")
    if target.exists():
        raise PathError("目标位置已存在同名对象，未执行移动")
    try:
        source_hash: str | None = tree_hash(source)
    except (OSError, PathError):
        source_hash = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
    except OSError as exc:
        log(
            action, result="fail", summary=summary, detail={"src": str(source), "dst": str(target), "error": str(exc)}
        )
        raise PathError(f"移动失败：{exc}") from exc
    detail = {"src": str(source), "dst": str(target), "src_hash": source_hash}
    try:
        detail["dst_hash"] = tree_hash(target)
    except (OSError, PathError):
        detail["dst_hash"] = None
    if extra:
        detail.update(extra)
    log(
        action,
        summary=summary,
        detail=detail,
        undoable=True,
    )
    return target


def open_folder(path: Path, *, dry_run: bool = False) -> dict:
    """在系统文件管理器中打开指定目录（不真正打开时可 dry_run）。"""
    folder = Path(path)
    if dry_run:
        return {"ok": True, "folder": str(folder), "message": f"将在文件管理器中打开：{folder}"}
    opener = shutil.which("xdg-open") or shutil.which("open") or shutil.which("explorer")
    if not opener:
        return {"ok": False, "folder": str(folder), "message": "未找到系统文件管理器命令，请复制路径后手动打开"}
    try:
        subprocess.Popen(
            [opener, str(folder)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return {"ok": False, "folder": str(folder), "message": f"打开失败：{exc}，请复制路径后手动打开"}
    return {"ok": True, "folder": str(folder), "message": f"已请求打开：{folder}"}


def undo_log(record: dict) -> str:
    """按单条日志撤销文件类写操作；失败抛出 PathError 说明原因。"""
    if record.get("kind") != logging_service.KIND_FILE:
        raise PathError("模型调用与情报抓取只留痕，不提供撤销")
    if not record.get("undoable"):
        raise PathError("该条记录不支持撤销")
    if record.get("undone_at"):
        raise PathError("该条记录已撤销过")

    detail = record.get("detail") or {}
    action = record.get("action")

    if action == "dir_create":
        path = Path(detail.get("path", ""))
        if not path.exists():
            raise PathError("目录已不存在，无需撤销")
        if not path.is_dir():
            raise PathError("目标已不是目录，无法撤销")
        if any(path.iterdir()):
            raise PathError("目录内已有文件，未撤销（避免误删内容）")
        try:
            path.rmdir()
        except OSError as exc:
            raise PathError(f"撤销失败：{exc}") from exc
        return f"已撤销创建目录：{path}"

    if action == "file_write":
        path = Path(detail.get("path", ""))
        backup = detail.get("backup")
        expected = detail.get("sha256")
        if expected:
            if not path.exists():
                raise PathError("文件已不存在，无法校验现场，未撤销")
            try:
                actual = sha256_file(path)
            except OSError as exc:
                raise PathError(f"无法读取文件校验现场：{exc}") from exc
            if actual != expected:
                raise PathError("文件内容已被修改（现场 hash 与日志不一致），未撤销；请手动确认后处理")
        try:
            if backup and Path(backup).exists():
                shutil.copy2(backup, path)
                return f"已用备份还原文件：{path}（备份 {backup}）"
            if path.exists():
                path.unlink()
                return f"已删除本次写入的文件：{path}"
        except OSError as exc:
            raise PathError(f"撤销失败：{exc}") from exc
        raise PathError("文件已不存在，无需撤销")

    if action in ("move", "archive"):
        src = Path(detail.get("src", ""))
        dst = Path(detail.get("dst", ""))
        if not dst.exists():
            raise PathError("目标位置已不存在，无法移回")
        expected = detail.get("dst_hash")
        if expected:
            try:
                actual = tree_hash(dst)
            except (OSError, PathError) as exc:
                raise PathError(f"无法读取目标校验现场：{exc}") from exc
            if actual != expected:
                raise PathError("目标内容已被改动（现场 hash 与日志不一致），未撤销；请手动确认后处理")
        if src.exists():
            raise PathError("原位置已存在同名对象，未撤销")
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
        except OSError as exc:
            raise PathError(f"撤销失败：{exc}") from exc
        return f"已移回原位置：{src}"

    raise PathError("该类型的操作不支持撤销")
