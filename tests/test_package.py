"""The distributed package must install one connected, complete plugin."""

import json
import re
import struct
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "pensieve"


def read_json(path):
    return json.loads(path.read_text())


def test_marketplace_preserves_existing_install_identity():
    catalogue = read_json(ROOT / ".claude-plugin/marketplace.json")
    assert catalogue["name"] == "pensieve"
    assert len(catalogue["plugins"]) == 1
    entry = catalogue["plugins"][0]
    assert entry["name"] == "pensieve"
    assert (ROOT / entry["source"]).resolve() == PLUGIN


def test_codex_marketplace_names_the_same_plugin_and_capitalises_it():
    # Codex and ChatGPT head a marketplace with its raw name unless its own
    # catalogue gives a display name; the Claude catalogue cannot.
    catalogue = read_json(ROOT / ".agents/plugins/marketplace.json")
    assert catalogue["name"] == "pensieve"
    assert catalogue["interface"]["displayName"] == "Pensieve"
    assert len(catalogue["plugins"]) == 1
    entry = catalogue["plugins"][0]
    assert entry["name"] == "pensieve"
    assert entry["source"]["source"] == "local"
    assert (ROOT / entry["source"]["path"]).resolve() == PLUGIN


def test_manifests_resolve_the_installed_components():
    claude = read_json(PLUGIN / ".claude-plugin/plugin.json")
    codex = read_json(PLUGIN / ".codex-plugin/plugin.json")
    assert claude["name"] == codex["name"] == "pensieve"
    assert "version" not in claude and "version" not in codex
    for field in ("mcpServers", "hooks"):
        assert (PLUGIN / codex[field]).exists(), field
    included = {PLUGIN / path for path in codex["skills"]}
    shared = {path.parent for path in (PLUGIN / "skills").glob("*/SKILL.md")}
    setup = PLUGIN / codex["extensions"]["com.openai"]["onboardingSkill"]
    assert setup.is_file()
    assert included == (shared - {PLUGIN / "skills/review"}) | {setup.parent}
    for name in ("pause", "resume", "status", "tree", "get-started"):
        skill = next(path for path in included if path.name == name)
        metadata = yaml.safe_load((skill / "agents/openai.yaml").read_text())
        assert metadata["policy"]["allow_implicit_invocation"] is False
    assert (PLUGIN / "hooks/hooks.json").is_file()
    # Codex 0.154.0's portable-root loader disables hooks. Keep the native
    # manifest until the package-reader probe proves the other format works.
    assert not (PLUGIN / "plugin.json").exists()


def test_the_claude_hooks_module_ships_beside_the_command_hooks():
    hooks = read_json(PLUGIN / "hooks/hooks.json")
    # One file holds both: command hooks under `hooks`, the module under `modules`.
    assert hooks["hooks"]
    [module] = hooks["modules"]
    assert (PLUGIN / "hooks" / module).is_file()
    claude = read_json(PLUGIN / ".claude-plugin/plugin.json")
    assert (PLUGIN / claude["types"]).is_file()
    # The state contract is declared under the plugin's own name.
    assert "'pensieve': {" in (PLUGIN / claude["types"]).read_text()
    # Codex loads its own adapter and never a hooks module.
    assert "modules" not in read_json(PLUGIN / "hooks/codex.json")
    assert "types" not in read_json(PLUGIN / ".codex-plugin/plugin.json")


def test_plugin_bundles_the_hosted_mcp_without_credentials():
    server = read_json(PLUGIN / ".mcp.json")["mcpServers"]["pensieve"]
    assert server["type"] == "http"
    assert server["url"] == "https://mcp.pensieve.uk/mcp"
    for field, client in (("headersHelper", "claude"), ("http_headers_helper", "codex")):
        assert client in server[field]
        assert "Authorization" not in server[field]
    assert not re.search(r"pcap_[A-Za-z0-9_-]{43}", json.dumps(server))


def test_codex_presentation_assets_are_bundled_pngs():
    interface = read_json(PLUGIN / ".codex-plugin/plugin.json")["interface"]
    for field in ("composerIcon", "logo", "logoDark"):
        relative = interface[field]
        assert relative.startswith("./assets/")
        path = (PLUGIN / relative).resolve()
        assert PLUGIN.resolve() in path.parents
        assert path.suffix == ".png"
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", field
        assert data[12:16] == b"IHDR", field
        width, height = struct.unpack(">II", data[16:24])
        assert width == height and 128 <= width <= 2048, field
    prompts = interface["defaultPrompt"]
    assert 1 <= len(prompts) <= 3
    assert all(0 < len(prompt) <= 128 for prompt in prompts)
    assert re.fullmatch(r"#[0-9A-Fa-f]{6}", interface["brandColor"])


def test_skills_have_valid_identity_and_a_visible_readme_entry():
    readme = (ROOT / "README.md").read_text()
    skills = list((PLUGIN / "skills").glob("*/SKILL.md"))
    assert skills
    for path in skills:
        source = path.read_text()
        match = re.match(r"\A---\n(.*?)\n---\n", source, re.DOTALL)
        assert match, path
        metadata = yaml.safe_load(match.group(1))
        name = metadata["name"]
        assert name == path.parent.name
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) and len(name) <= 64
        assert 0 < len(metadata["description"]) <= 1024
        assert len(metadata["metadata"].get("summary", "")) <= 200
        if "control" in metadata["metadata"]:
            # A command the capture hook answers; its file is only read on failure.
            assert metadata["metadata"]["control"] == name
            assert metadata["disable-model-invocation"] is True
            assert "role" not in metadata["metadata"]
            assert f"`/pensieve:{name}`" in readme and f"`$pensieve:{name}`" in readme
            assert "**not**" in source
        elif "view" in metadata["metadata"]:
            # A command the Claude Code hooks module answers; its file is read where
            # that module is not loaded, so it must say nothing happened.
            assert metadata["metadata"]["view"] == name
            assert metadata["disable-model-invocation"] is True
            assert "role" not in metadata["metadata"]
            assert f"`/pensieve:{name}" in readme
            assert f"/pensieve:{name}" in source
            assert f"'pensieve:{name}'" in (PLUGIN / "hooks/register.tsx").read_text()
        else:
            # A role, or the one skill that is neither a role nor a command.
            assert metadata["metadata"].get("role") or name == "company-context"
            assert f"`{name}`" in readme


def test_the_pause_commands_are_the_skills_the_hook_recognises():
    import capture_pause

    controls = {
        path.parent.name
        for path in (PLUGIN / "skills").glob("*/SKILL.md")
        if "\n  control: " in path.read_text()
    }
    assert {"pensieve:" + name for name in controls} == set(capture_pause.CONVERSATION_COMMANDS)
    [expansion] = read_json(PLUGIN / "hooks/hooks.json")["hooks"]["UserPromptExpansion"]
    for command in capture_pause.CONVERSATION_COMMANDS:
        assert re.fullmatch(expansion["matcher"], command)
    assert not re.fullmatch(expansion["matcher"], "pensieve:chief-of-staff")
    [hook] = expansion["hooks"]
    assert "conversation_capture.py" in hook["command"]


@pytest.mark.parametrize("client,filename", [("claude", "hooks.json"), ("codex", "codex.json")])
def test_host_adapters_use_command_briefing_and_preserve_capture(client, filename):
    hooks = read_json(PLUGIN / "hooks" / filename)["hooks"]
    expected = {"SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"}
    # Claude names an expanded command in its own event; Codex has none, and its
    # `PreToolUse` can only refuse a call, so no Codex hook binds or approves one.
    assert set(hooks) == expected | {"PostToolUse", "SubagentStart"} | (
        {"PreToolUse", "UserPromptExpansion"} if client == "claude" else set()
    )
    flattened = [hook for entries in hooks.values() for entry in entries for hook in entry["hooks"]]
    assert all(hook["type"] == "command" for hook in flattened)
    assert all(" --client " + client in hook["command"] for hook in flattened)
    for event in ("SessionStart", "UserPromptSubmit"):
        scripts = [h["command"] for g in hooks[event] for h in g["hooks"]]
        assert len(scripts) == 2
        assert "context_briefing.py" in scripts[0]
        assert "conversation_capture.py" in scripts[1]
        assert all("context_receipt.py" not in command for command in scripts)
    if client == "claude":
        import context_briefing

        # The host runs the hook only for a matched name and the helper binds
        # only a listed one, so a name in one and not the other is never bound.
        servers = [
            prefix[len("mcp__") : -len("__")] for prefix in context_briefing.BOUND_TOOL_PREFIXES
        ]
        [binding] = hooks["PreToolUse"]
        assert binding["matcher"] == "^mcp__(" + "|".join(servers) + ")__.*$"
        assert re.fullmatch(binding["matcher"], "mcp__Pensieve__search")
        assert not re.fullmatch(binding["matcher"], "mcp__pensieve-dev__search")
    # Every subagent type is briefed, from local state alone: no capture hook.
    [subagent] = hooks["SubagentStart"]
    assert "matcher" not in subagent
    [briefing] = subagent["hooks"]
    assert "context_briefing.py" in briefing["command"]
    # Anchors watch the shell tool only, which both hosts name `Bash`.
    assert len(hooks["PostToolUse"]) == 1
    assert hooks["PostToolUse"][0]["matcher"] == "^Bash$"
    [anchor] = hooks["PostToolUse"][0]["hooks"]
    assert "git_anchor.py" in anchor["command"]
    for script in ("context_briefing", "context_receipt", "conversation_capture", "git_anchor"):
        assert (PLUGIN / "scripts" / (script + ".py")).is_file()
    # Codex records a turn's completion after Stop, so its last hook needs upload room.
    limit = 1 if client == "claude" else 3
    assert all(hook["timeout"] == limit for group in hooks["SessionEnd"] for hook in group["hooks"])


def frontmatter(path):
    match = re.match(r"\A---\n(.*?)\n---\n", path.read_text(), re.DOTALL)
    assert match, path
    return yaml.safe_load(match.group(1)) or {}


def test_the_researcher_agent_holds_exactly_the_read_only_tools():
    import context_briefing

    [path] = (PLUGIN / "agents").glob("*.md")
    agent = frontmatter(path)
    assert agent["name"] == path.stem == "researcher"
    assert agent["model"] == "haiku"
    # The tools the hook approves are the tools the agent may call: no write
    # tool, and a new tool reaches neither until it is listed as read-only.
    assert set(agent["tools"].split(", ")) == {
        context_briefing.PLUGIN_TOOL_PREFIX + tool for tool in context_briefing.READ_ONLY_TOOLS
    }
    # Claude Code ignores these on a plugin's agent; naming one would mislead.
    assert not {"hooks", "mcpServers", "permissionMode", "disallowedTools"} & set(agent)
    # Codex loads only what its manifest names.
    assert "agents" not in read_json(PLUGIN / ".codex-plugin/plugin.json")


def test_the_eval_suite_is_mocked_and_evaluates_a_copy_without_hooks():
    import context_briefing

    evals = PLUGIN / "evals"
    cases = sorted(path.parent for path in evals.glob("*/prompt.md"))
    assert {case.name for case in cases} >= {
        "company-question-reads-pensieve",
        "answer-keeps-citation-link",
        "chief-of-staff-triggers",
        "head-of-product-triggers",
        "head-of-growth-triggers",
        "coding-question-skips-pensieve",
    }
    for case in cases:
        # No case may reach into the hooks: the runner leaves them out of its copy.
        assert "env" not in frontmatter(case / "prompt.md")
        graders = [frontmatter(path) for path in (case / "graders").glob("*.md")]
        assert graders
        assert {grader["type"] for grader in graders} <= {"tool_used", "tool_order", "regex", "llm"}
    # Only tools that read are mocked, so no case can write, and the server
    # directory is the name the plugin's MCP configuration gives it.
    [server] = (evals / "mocks").iterdir()
    assert server.name in read_json(PLUGIN / ".mcp.json")["mcpServers"]
    assert {path.stem for path in server.glob("*.md")} == context_briefing.READ_ONLY_TOOLS
    for skill in ("chief-of-staff", "head-of-product", "head-of-growth"):
        assert skill in (evals / f"{skill}-triggers/graders/skill-fired.md").read_text()
    assert "pensieve/evals/results/" in (ROOT / ".gitignore").read_text()
    runner = (evals / "run.py").read_text()
    assert 'ignore_patterns("hooks", "results")' in runner
    # A top-level bin/ is the one directory Chat and Cowork refuse to install.
    assert not (PLUGIN / "bin").exists()
