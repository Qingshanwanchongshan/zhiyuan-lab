"""LAN node demonstration.

Server:
    python -m zhiyuan_rag.demos.lan_remote_demo server --workspace demo.sqlite3
Client:
    python -m zhiyuan_rag.demos.lan_remote_demo client --question "报名截止日期？"
"""
from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path
from threading import Event

from ..services.qa_service import QuestionService
from ..services.remote_node import RemoteAdapter, RemoteNodeServer, question_service_handler


def main():
    parser = ArgumentParser(description="知源长度前缀 JSON Socket 联机演示")
    subparsers = parser.add_subparsers(dest="command", required=True)
    server = subparsers.add_parser("server")
    server.add_argument("--host", default="0.0.0.0")
    server.add_argument("--port", type=int, default=8765)
    server.add_argument("--token", default="zhiyuan-demo")
    server.add_argument("--workspace", type=Path, default=Path("remote-workspace.sqlite3"))
    client = subparsers.add_parser("client")
    client.add_argument("--host", default="127.0.0.1")
    client.add_argument("--port", type=int, default=8765)
    client.add_argument("--token", default="zhiyuan-demo")
    client.add_argument("--question", required=True)
    client.add_argument("--deep", action="store_true")
    args = parser.parse_args()

    if args.command == "client":
        result = RemoteAdapter(args.host, args.port, args.token).ask(args.question, deep=args.deep)
        final = result["final"]
        print(final.get("text", ""))
        for number, source in final.get("citations", {}).items():
            print(f"[{number}] {source['title']} 第 {source['page']} 页")
        return 0

    service = QuestionService(workspace_path=args.workspace)
    node = RemoteNodeServer(
        question_service_handler(service), args.host, args.port, args.token,
    )
    host, port = node.address
    print(f"远程节点监听 {host}:{port}，使用 Ctrl+Break 或终止进程退出")
    try:
        node._server.serve_forever()
    finally:
        node._server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
