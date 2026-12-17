"""Local/demo launcher. Use a WSGI server for a deployed service."""
import argparse
from . import create_app

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='SudoCode storefront (local demo)')
    parser.add_argument('--port', type=int, default=5050)
    args = parser.parse_args()
    create_app().run(host='127.0.0.1', port=args.port, debug=False, use_reloader=False)
