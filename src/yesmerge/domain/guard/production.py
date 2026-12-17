"""The production rules, a fixed set by effect. The guard refuses a command whose effect nothing undoes:
Docker's destructive commands and a dropped production database. It warns on a command that writes
production: one under the owner role, `psql` to the production database as a role that can write, and the
production migration. A command of the project's production reads gets none of these warnings. Every
other command runs. `state.py` refuses the deletion of a state folder."""

import re
import shlex
from collections.abc import Mapping

from yesmerge.domain.guard.verdicts import OWNER_ROLE_RULE, GuardContext, RuleText, Verdict, refuse, warn
from yesmerge.models.guard import ProductionMigrate

PRODUCTION_DB_WRITE_RULE = "production-db-write"
PRODUCTION_MIGRATION_RULE = "production-migration"
PRODUCTION_DB_DROP_RULE = "production-db-drop"
DOCKER_DESTRUCTIVE_RULE = "docker-destructive"
#: The rules whose warnings and refusals the weekly health report lists, and whose warnings a production read skips.
PRODUCTION_RULES = frozenset(
    {
        OWNER_ROLE_RULE,
        PRODUCTION_DB_WRITE_RULE,
        PRODUCTION_MIGRATION_RULE,
        PRODUCTION_DB_DROP_RULE,
        DOCKER_DESTRUCTIVE_RULE,
    }
)
_DOCKER_DESTRUCTIVE = (["volume", "rm"], ["volume", "prune"], ["system", "prune"])
_PSQL_URL_USER = re.compile(r"^(?:postgres(?:ql)?://)([^:@/]+)(?::[^@/]*)?@")
#: The programs whose words may hold the SQL of a dropped database, as in `docker exec pg psql -c "..."`.
_SQL_PROGRAMS = frozenset({"psql", "dropdb"})
#: The options of `dropdb` whose value is the next word.
_DROPDB_VALUE_OPTIONS = frozenset({"-h", "--host", "-p", "--port", "-U", "--username", "--maintenance-db"})
_PRODUCTION_WRITE_CONSEQUENCE = (
    "Nothing undoes the write until production is restored from a backup, so the weekly health report lists the "
    "confirmed warning."
)


def _holds(assignment: str, assignments: Mapping[str, str], context: GuardContext) -> bool:
    name, _, value = assignment.partition("=")
    return context.effective(name, assignments) == value


def owner_role(assignments: Mapping[str, str], context: GuardContext) -> Verdict | None:
    """A warning on any command under an assignment that reaches production as its owner role, inline or
    inherited, from any checkout."""
    entry = next((entry for entry in context.rules.production.environment if _holds(entry, assignments, context)), None)
    if entry is None:
        return None
    return warn(
        OWNER_ROLE_RULE,
        RuleText(
            fact=f"The assignment {entry} runs the command as the owner of the production database.",
            consequence=_PRODUCTION_WRITE_CONSEQUENCE,
            route="Leave a write to the project's scheduled pipeline, or read production as a read-only role.",
        ),
    )


def _migrate_subcommand(tokens: list[str], migrate: ProductionMigrate) -> str | None:
    """The first operand after the migration module, past the value of `--target` wherever it falls."""
    module_file = f"{migrate.module.replace('.', '/')}.py"
    start = next((index for index, token in enumerate(tokens) if migrate.module in token or module_file in token), None)
    if start is None:
        return None
    arguments = iter(tokens[start + 1 :])
    for candidate in arguments:
        if candidate == "--target":
            next(arguments, None)
        elif not candidate.startswith("-"):
            return candidate
    return None


def production_migration(tokens: list[str], context: GuardContext) -> Verdict | None:
    """A warning on a command that names the production target and no read subcommand of the migration
    module, which writes production. `yesmerge deliver` applies a delivery's migrations itself."""
    migrate = context.rules.production.migrate
    if migrate is None or _migrate_subcommand(tokens, migrate) in migrate.read_commands:
        return None
    names_target = any(
        token == f"--target={migrate.target}"
        or (token == "--target" and tokens[index + 1 : index + 2] == [migrate.target])
        for index, token in enumerate(tokens)
    )
    if not names_target:
        return None
    return warn(
        PRODUCTION_MIGRATION_RULE,
        RuleText(
            fact="The command applies migrations to production outside a delivery.",
            consequence="Production then runs a schema that no gate checked against the code that reads it.",
            route=context.rules.routes.merge,
        ),
    )


def _psql_database(tokens: list[str], assignments: Mapping[str, str], context: GuardContext, database: str) -> bool:  # noqa: PLR0913
    for index, token in enumerate(tokens):
        if token in {"-d", "--dbname"} and tokens[index + 1 : index + 2] == [database]:
            return True
        if f"dbname={database}" in token or token.rstrip("/").endswith(f"/{database}"):
            return True
    explicit = any(token in {"-d", "--dbname"} or token.startswith("--dbname=") or "://" in token for token in tokens)
    return not explicit and context.effective("PGDATABASE", assignments) == database


def _psql_role(tokens: list[str], assignments: Mapping[str, str], context: GuardContext) -> str | None:
    for index, token in enumerate(tokens):
        if token in {"-U", "--username"} and index + 1 < len(tokens):
            return tokens[index + 1]
        if token.startswith("--username="):
            return token.removeprefix("--username=")
        if (match := _PSQL_URL_USER.match(token)) is not None:
            return match.group(1)
    return context.effective("PGUSER", assignments)


def production_psql(tokens: list[str], assignments: Mapping[str, str], context: GuardContext) -> Verdict | None:
    """`psql` to the production database runs as a read-only role, which the database itself keeps
    from writing, and is warned as any other role."""
    production = context.rules.production
    if tokens[0] != "psql" or production.database is None:
        return None
    if not _psql_database(tokens, assignments, context, production.database):
        return None
    if _psql_role(tokens, assignments, context) in production.read_only_roles:
        return None
    roles = " or ".join(production.read_only_roles)
    return warn(
        PRODUCTION_DB_WRITE_RULE,
        RuleText(
            fact="`psql` connects to the production database as a role that can write.",
            consequence=_PRODUCTION_WRITE_CONSEQUENCE,
            route=f"Connect as the read-only role {roles}.",
        ),
    )


def _dropdb_operand(tokens: list[str]) -> str | None:
    """The database that `dropdb` drops: its last word that is no option and no option's value."""
    operand = None
    words = iter(tokens[tokens.index("dropdb") + 1 :])
    for word in words:
        if word in _DROPDB_VALUE_OPTIONS:
            next(words, None)
        elif not word.startswith("-"):
            operand = word
    return operand


def _drops(tokens: list[str], database: str) -> bool:
    """Whether `dropdb` drops the database, or a word holds the SQL `DROP DATABASE` of it."""
    if "dropdb" in tokens and _dropdb_operand(tokens) == database:
        return True
    statement = re.compile(
        rf"\bdrop\s+database\s+(?:if\s+exists\s+)?\"?{re.escape(database)}\"?(?![\w$])", re.IGNORECASE
    )
    return any(statement.search(token) for token in tokens)


def production_drop(tokens: list[str], context: GuardContext) -> Verdict | None:
    """A refusal of `dropdb` or `DROP DATABASE` of the production database, by `psql` or `dropdb`, also
    inside `docker exec`."""
    database = context.rules.production.database
    if database is None or _SQL_PROGRAMS.isdisjoint(tokens) or not _drops(tokens, database):
        return None
    return refuse(
        PRODUCTION_DB_DROP_RULE,
        RuleText(
            fact=f"The command drops the production database {database}.",
            consequence="Every write since the newest backup is lost.",
            route="Keep the production database, and drop only a development copy of it.",
        ),
    )


def production_read(tokens: list[str], context: GuardContext) -> bool:
    """Whether the words start with the words of a command of `[guard.production] read_commands`."""
    return any(
        tokens[: len(read_words)] == read_words
        for read_words in (shlex.split(command) for command in context.rules.production.read_commands)
    )


def docker_destructive(tokens: list[str]) -> Verdict | None:
    if tokens[0] != "docker" or tokens[1:3] not in _DOCKER_DESTRUCTIVE:
        return None
    return refuse(
        DOCKER_DESTRUCTIVE_RULE,
        RuleText(
            fact="The command deletes Docker volumes, which hold databases and logs.",
            consequence="Nothing brings the deleted data back.",
            route="Restart the containers.",
        ),
    )
