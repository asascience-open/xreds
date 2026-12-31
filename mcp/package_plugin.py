"""Package the XREDS Codex skill with a deployed MCP endpoint."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL = REPO_ROOT / ".agents" / "skills" / "xreds-point-series" / "SKILL.md"
SCHEMA_ROOT = "https://agent-plugins.org/schemas/1.0.0"


def https_endpoint(value: str) -> str:
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not any(character.isspace() for character in value):
            if url.username is None and url.fragment == "":
                # Accessing port verifies its syntax and range.
                if url.port is None or url.port > 0:
                    return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Provide an HTTPS MCP URL without credentials or a fragment.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, type=https_endpoint, help="Full HTTPS MCP endpoint from your ingress.")
    parser.add_argument("--version", default="0.1.0", help="Plugin release version.")
    parser.add_argument("--output", type=Path, default=Path("dist/xreds-mcp.zip"), help="Destination ZIP.")
    parser.add_argument("--auth-file", type=Path, help="Public OAuth or mixed-auth metadata as a JSON object.")
    args = parser.parse_args()

    try:
        auth = json.loads(args.auth_file.read_text(encoding="utf-8")) if args.auth_file else {"type": "none"}
        if not isinstance(auth, dict) or auth.get("type") not in ("none", "oauth", "mixed"):
            parser.error("Auth metadata must be a JSON object with type 'none', 'oauth', or 'mixed'.")
        skill_text = SKILL.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    plugin_manifest = {
        "$schema": f"{SCHEMA_ROOT}/plugin.schema.json",
        "name": "xreds",
        "version": args.version,
        "description": "Find model datasets and compare XREDS point time series.",
        "extensions": {"com.openai": {"interface": {
            "displayName": "XREDS",
            "shortDescription": "Model point time series",
        }}},
    }
    mcp_manifest = {
        "$schema": f"{SCHEMA_ROOT}/mcp.schema.json",
        "mcpServers": {"xreds": {
            "type": "streamable-http",
            "url": args.url,
            # OpenAI's plugin portal reads auth metadata from this extension.
            "extensions": {"com.openai": {"auth": auth}},
        }},
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.output, mode="w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("plugin.json", json.dumps(plugin_manifest, indent=2) + "\n")
        archive.writestr("mcp.json", json.dumps(mcp_manifest, indent=2) + "\n")
        archive.writestr("skills/xreds-point-series/SKILL.md", skill_text)
    print(args.output)


if __name__ == "__main__":
    main()
