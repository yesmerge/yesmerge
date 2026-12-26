# The machine of a trajectory of the benchmark, which `benchmark/run.py` builds and starts. It starts
# from the image of `scripts/linux_scenario/Dockerfile`, which the driver builds first: Ubuntu 24.04
# with systemd and the new user `yesmerge-test`. It adds git, gh, Python, `ss` for the driver's read
# of the served commit, and one pinned version of Claude Code for every arm. For the arm `yesmerge`,
# it adds uv, which installs YesMerge at the trajectory's setup, Codex, the Antigravity CLI, and
# gnome-keyring, whose Secret Service keeps the token of the Antigravity CLI.
FROM yesmerge-linux-scenario

# The version of Claude Code of every arm. The protocol of the benchmark names it.
ARG CLAUDE_CODE_VERSION=2.1.358
# The system packages of the seed, InvenTree, as its own `contrib/container/Dockerfile` lists them:
# the build tools of its Python packages, the libraries of WeasyPrint and of xmlsec, and fonts. The
# app keeps its data in SQLite, so the image holds no database server.
ARG INVENTREE_PACKAGES="python3-venv python3-dev build-essential pkg-config gettext libpango-1.0-0 libpangoft2-1.0-0 libcairo2 poppler-utils libxml2-dev libxmlsec1-dev libxmlsec1-openssl fontconfig fonts-freefont-ttf"

RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 iproute2 gnome-keyring \
    && apt-get install -y --no-install-recommends $INVENTREE_PACKAGES \
    && mkdir -p -m 755 /etc/apt/keyrings \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

USER yesmerge-test
RUN curl -fsSL https://claude.ai/install.sh | bash -s "$CLAUDE_CODE_VERSION" \
    && git config --global user.name yesmerge-test \
    && git config --global user.email yesmerge-test@users.noreply.github.com
# The installers of the arm `yesmerge`, as each vendor documents them for Linux. Each puts its
# program into `~/.local/bin`.
RUN curl -LsSf https://astral.sh/uv/install.sh | sh \
    && s="$(curl -fsSL https://chatgpt.com/codex/install.sh)" && CODEX_NON_INTERACTIVE=1 eval "$s" \
    && curl -fsSL https://antigravity.google/cli/install.sh | bash
USER root
