"""Start the local workbench from the repository root."""

import argparse
import webbrowser

from .server import Studio


def main():
    parser = argparse.ArgumentParser(description="Paper2Run 本地工作台")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    with Studio(port=args.port) as server:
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
