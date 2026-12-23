import argparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def main(argv=None, serve=None):
    parser = argparse.ArgumentParser(prog="python -m denial_appeals.web")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="invented cases and recorded answers: no key, no model (or set DENIAL_APPEALS_DEMO=1)",
    )
    args = parser.parse_args(argv)
    if serve is None:
        import uvicorn

        serve = uvicorn.run
    from denial_appeals.web.app import create_app

    # None leaves the choice to DENIAL_APPEALS_DEMO.
    app = create_app(allowed_hosts=[args.host], demo=True if args.demo else None)
    serve(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
