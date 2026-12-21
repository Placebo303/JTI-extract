"""Allow ``python -m jti_extract`` to run the extraction CLI."""

from .cli.raw_aligned import main

if __name__ == "__main__":
    raise SystemExit(main())
