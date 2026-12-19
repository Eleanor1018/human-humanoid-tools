"""Allow process-isolated workers to launch the installed CLI with this interpreter."""

from .main import app

if __name__ == "__main__":
    app()
