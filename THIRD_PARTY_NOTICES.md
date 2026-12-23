# Third-Party Notices

TawzeefAI uses the direct dependencies below. License identifiers are summarized from package metadata and upstream project notices; the linked upstream project and distribution license files control. This inventory does not replace the notices for transitive dependencies or operating-system packages. Recheck the resolved artifacts and include required license files when preparing a release.

## Runtime Python dependencies

| Package | License | Upstream |
|---|---|---|
| FastAPI | MIT | [PyPI](https://pypi.org/project/fastapi/) |
| Uvicorn | BSD-3-Clause | [PyPI](https://pypi.org/project/uvicorn/) |
| wsproto | MIT | [PyPI](https://pypi.org/project/wsproto/) |
| h11 | MIT | [PyPI](https://pypi.org/project/h11/) |
| Pydantic | MIT | [PyPI](https://pypi.org/project/pydantic/) |
| pydantic-settings | MIT | [PyPI](https://pypi.org/project/pydantic-settings/) |
| email-validator | Unlicense | [PyPI](https://pypi.org/project/email-validator/) |
| SQLAlchemy | MIT | [PyPI](https://pypi.org/project/SQLAlchemy/) |
| Alembic | MIT | [PyPI](https://pypi.org/project/alembic/) |
| Psycopg | LGPL-3.0-only | [PyPI](https://pypi.org/project/psycopg/) |
| pgvector (Python adapter) | MIT | [PyPI](https://pypi.org/project/pgvector/) |
| argon2-cffi | MIT | [PyPI](https://pypi.org/project/argon2-cffi/) |
| PyOTP | MIT | [PyPI](https://pypi.org/project/pyotp/) |
| cryptography | Apache-2.0 OR BSD-3-Clause | [PyPI](https://pypi.org/project/cryptography/) |
| python-multipart | Apache-2.0 | [PyPI](https://pypi.org/project/python-multipart/) |
| HTTPX | BSD-3-Clause | [PyPI](https://pypi.org/project/httpx/) |
| pypdf | BSD-3-Clause | [PyPI](https://pypi.org/project/pypdf/) |
| pdfplumber | MIT | [PyPI](https://pypi.org/project/pdfplumber/) |
| python-docx | MIT | [PyPI](https://pypi.org/project/python-docx/) |
| Pillow | MIT-CMU | [PyPI](https://pypi.org/project/pillow/) |
| NumPy | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | [PyPI](https://pypi.org/project/numpy/) |
| jsonschema | MIT | [PyPI](https://pypi.org/project/jsonschema/) |
| psutil | BSD-3-Clause | [PyPI](https://pypi.org/project/psutil/) |

## Development dependencies

| Package | License | Upstream |
|---|---|---|
| pytest | MIT | [PyPI](https://pypi.org/project/pytest/) |
| pytest-asyncio | Apache-2.0 | [PyPI](https://pypi.org/project/pytest-asyncio/) |
| Ruff | MIT | [PyPI](https://pypi.org/project/ruff/) |
| ReportLab | BSD license; see the distribution's `LICENSE` file | [PyPI](https://pypi.org/project/reportlab/) |
| pip-audit | Apache-2.0 | [PyPI](https://pypi.org/project/pip-audit/) |

## Database, proxy, and container images

- PostgreSQL 16 is distributed under the [PostgreSQL License](https://www.postgresql.org/about/licence/).
- The pgvector PostgreSQL extension is distributed under the [PostgreSQL License](https://github.com/pgvector/pgvector/blob/master/LICENSE). The Python adapter is a separate MIT-licensed package listed above.
- The optional Caddy 2 container is distributed under the [Apache License 2.0](https://github.com/caddyserver/caddy/blob/master/LICENSE).
- The `python:3.12-slim` base image and its Debian packages have their own notices. Consult the image's package metadata and Debian copyright files when redistributing an image.
- CI uses the upstream [`actions/checkout`](https://github.com/actions/checkout) and [`actions/setup-python`](https://github.com/actions/setup-python) actions; those are build-time services, not bundled application libraries.

The UI does not bundle third-party JavaScript libraries or fonts and does not load external CDN assets.
