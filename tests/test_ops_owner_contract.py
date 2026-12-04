"""Release gate: new command literals in runtime modules need an owner route
or a documented non-owner reason. This is a coverage tripwire, not proof of
end-to-end domain behavior. Actual operation tests are required as well."""
import ast
import re
from pathlib import Path
import pytest
from ops_agent import owner_capabilities as cap

EXCLUDED={
    "/chatid":"group identity diagnostic, no private equivalent",
    "/report":"employee attestation",
    "/shift":"employee attendance/report",
    "/perish_buy":"employee factual purchase receipt",
    "/perish_check":"employee inspection attestation",
    "/perish_waste":"employee factual waste receipt",
    "/checklist":"group card retrieval; owner uses /checklist_status",
    "/checklist_issue":"employee checklist observation",
    "/stage":"internal staging API path",
    "/owner_unknown":"router sentinel",
    "/capabilities":"owner catalog handled by entrypoint",
    "/missions":"goal-runtime mission status entrypoint",
    "/workflow_stats":"private authenticated mission-desk statistics entrypoint (tested in test_ops_agent_runtime)",
    "/intent_default":"private authenticated mission-desk preference entrypoint, not a delegated tool",
}
MODULES=("core","staff_v14","jackclub/desk","iiko_bridge","stock_v22",
    "shift_checklist","jackside","memory_v2","memory_journal","media_v1",
    "filedesk","developer","report_profiles","writing","manager","ui","releases")

def test_owner_command_surface_is_registered_or_explicitly_excluded():
    root=Path(__file__).resolve().parents[1]/"ops_agent"
    found=set()
    for module in MODULES:
        tree=ast.parse((root/(module+".py")).read_text())
        found.update(n.value for n in ast.walk(tree) if isinstance(n,ast.Constant)
            and isinstance(n.value,str) and re.fullmatch(r"/[a-z][a-z0-9_]{1,39}",n.value))
    assert not (found-set(EXCLUDED)-cap.COMMANDS), "New capability needs owner entrypoint or documented exception"
    assert not (set(EXCLUDED)&cap.COMMANDS)

@pytest.mark.parametrize("command",sorted(cap.COMMANDS))
def test_registered_command_has_explicit_private_gateway(command):
    assert cap.canonical(command)==command
    assert cap.resolve("/owner "+command)==command
    assert cap.route_for(command) in {"jackclub","developer","report_profile","files","media","core"}
    assert cap.canonical(command+"@Jack") == command
