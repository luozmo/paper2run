"""Build from the working tree or a trusted local team revision."""

import argparse
import subprocess
import zipfile
from pathlib import Path

from .build import OUT, build


def main():
    parser = argparse.ArgumentParser(description="制作并隔离验证 Windows x64 便携包")
    parser.add_argument("--core-ref", help="受信任的本地团队提交，默认用工作区代码")
    parser.add_argument("--label", default="Paper2Run", help="新目录和压缩包的名称")
    parser.add_argument(
        "--output-dir", type=Path, default=OUT, help="输出与临时验证目录"
    )
    args = parser.parse_args()
    try:
        path = build(args.label, args.core_ref, args.output_dir)
    except (
        OSError,
        ValueError,
        RuntimeError,
        ImportError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as exc:
        parser.exit(1, f"构建失败。{exc}\n")
    print(f"已验证 {path} ({path.stat().st_size / 1024**2:.1f} MiB)")


if __name__ == "__main__":
    main()
