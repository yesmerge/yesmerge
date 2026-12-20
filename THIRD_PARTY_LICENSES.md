# Third-party licenses

YesMerge installs these packages to run. Each package keeps its own license, and an install of
YesMerge downloads each package from PyPI with its license file. YesMerge copies no code of these
packages into its own files.

| Package | License |
|---|---|
| annotated-doc | MIT |
| annotated-types | MIT |
| anyio | MIT |
| click | BSD-3-Clause |
| fastapi | MIT |
| h11 | MIT |
| idna | BSD-3-Clause |
| jinja2 | BSD-3-Clause |
| markdown | BSD-3-Clause |
| markupsafe | BSD-3-Clause |
| psutil | BSD-3-Clause |
| pydantic | MIT |
| pydantic-core | MIT |
| pyyaml | MIT |
| starlette | BSD-3-Clause |
| tomlkit | MIT |
| typing-extensions | PSF-2.0 |
| typing-inspection | MIT |
| uvicorn | BSD-3-Clause |

`tests/test_third_party_licenses.py` fails when this table and the runtime packages of `uv.lock`
differ. Add a row for each new runtime package, with the license that its package metadata names.
