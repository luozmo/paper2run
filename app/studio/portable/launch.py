"""Entry point copied to the root of an extracted portable edition."""

import os
import sys
import tempfile
from pathlib import Path


def check_folder(root: Path) -> None:
    for name in (
        "app/studio/web/index.html",
        "app/studio/web/app.js",
        "app/prompts/base_rules.md",
        "scripts/run_paper.py",
        "runtime/msvcp140.dll",
    ):
        if not (root / name).is_file():
            raise RuntimeError(f"缺少 {name}。请完整解压便携包后再启动。")
    try:
        jobs = root / "artifacts" / "studio"
        jobs.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=jobs) as check:
            check.write(b"ok")
    except OSError as exc:
        raise RuntimeError(
            "无法写入任务目录。请检查剩余空间，将整个文件夹解压到有写入权限的本地目录。"
        ) from exc


def start() -> None:
    root = Path(__file__).resolve().parent
    os.chdir(root)
    check_folder(root)
    from app.studio.__main__ import main

    if sys.argv[1:] == ["--check"]:
        print("Paper2Run 文件、运行环境和任务目录检查通过。")
        return
    if "--no-open" in sys.argv:
        sys.argv.remove("--no-open")
    elif "--open" not in sys.argv:
        sys.argv.append("--open")
    print("请保留此窗口。按 Ctrl+C 停止工作台。", flush=True)
    main()


if __name__ == "__main__":
    try:
        start()
    except RuntimeError as exc:
        sys.exit(str(exc))
    except ImportError as exc:
        sys.exit(
            f"无法加载组件 {exc.name or ''}。请在 64 位 Windows 上重新完整解压便携包。"
        )
    except OSError as exc:
        if getattr(exc, "winerror", None) in {10013, 10048}:
            sys.exit("端口不可用。请检查是否已经启动，或运行 Start.cmd --port 0。")
        sys.exit("工作台启动失败，请检查目录权限和剩余空间。")
