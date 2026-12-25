"""Start the local workbench from the repository root."""

import argparse
import errno
import webbrowser

from .server import Studio


def main():
    parser = argparse.ArgumentParser(description="Paper2Run 本地工作台")
    parser.add_argument("--port", type=int)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    try:
        service = Studio(port=8767 if args.port is None else args.port)
    except OSError as exc:
        if args.port is not None or exc.errno not in {errno.EADDRINUSE, 10048}:
            raise
        service = Studio(port=0)
    with service as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print("Paper2Run  " + url, flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
