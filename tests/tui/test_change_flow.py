"""Editing tags from the key press to the record, with moto (P3-19: TUI-15, MUT-03 to MUT-14)."""

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws
from textual.pilot import Pilot
from textual.widgets import DataTable, Input, Static

from aws_ops_pane import resources  # noqa: F401  (registers the adapters)
from aws_ops_pane.audit.record import ChangeStatus
from aws_ops_pane.config import paths
from aws_ops_pane.config.settings import ProfileRule, Settings
from aws_ops_pane.config.startup import Startup
from aws_ops_pane.core.graph import ResourceGraph
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.registry import registry
from aws_ops_pane.mutation.document import check_document
from aws_ops_pane.mutation.editor import Draft
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.tui.app import OpsPaneApp
from aws_ops_pane.tui.screens.change import (
    ConfirmApplyScreen,
    PreviewScreen,
    ProblemsScreen,
    ResultScreen,
)
from aws_ops_pane.tui.screens.detail import DetailScreen
from aws_ops_pane.tui.screens.dialogs import ConfirmScreen, PickerScreen
from aws_ops_pane.tui.screens.history import HistoryScreen, RecordScreen
from aws_ops_pane.tui.services import AwsServices
from aws_ops_pane.tui.widgets.bars import KeyHints
from aws_ops_pane.tui.widgets.resource_table import ResourceTable
from tests.audit.helpers import git
from tests.conftest import TEST_REGION
from tests.tui.fakes import text_of

type Edit = Callable[[str], str | int]
"""Returns the new text, or the exit code of an editor that changed nothing."""


class World:
    """moto, the scripted editor and the audit directory of one test."""

    def __init__(self, tmp_path: Path) -> None:
        self.ec2 = boto3.client("ec2", region_name=TEST_REGION)
        for vpc in self.ec2.describe_vpcs()["Vpcs"]:
            for subnet in self.ec2.describe_subnets()["Subnets"]:
                self.ec2.delete_subnet(SubnetId=subnet["SubnetId"])
            self.ec2.delete_vpc(VpcId=vpc["VpcId"])
        self.vpc_id = self.ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
        self.tag(Name="main", Old="1")
        self.audit = tmp_path / "audit"
        self.edits: list[Edit] = []
        self.seen: list[str] = []

    def tag(self, **tags: str) -> None:
        pairs: Any = [{"Key": key, "Value": value} for key, value in tags.items()]
        self.ec2.create_tags(Resources=[self.vpc_id], Tags=pairs)

    @property
    def tags(self) -> dict[str, str]:
        (vpc,) = self.ec2.describe_vpcs(VpcIds=[self.vpc_id])["Vpcs"]
        return {tag["Key"]: tag["Value"] for tag in vpc.get("Tags", [])}

    def edit(self, _service: ChangeService, draft: Draft) -> int:
        text = draft.read()
        self.seen.append(text)
        result = self.edits.pop(0)(text)
        if isinstance(result, int):
            return result
        draft.write(result)
        return 0

    @property
    def drafts(self) -> list[Path]:
        return sorted(paths.drafts_dir().glob("*"))

    def app(self, *, read_only: bool = False, protected: bool = False) -> OpsPaneApp:
        rules = (ProfileRule(match="dev", protected=protected),)
        services = AwsServices(Settings(profile_rules=rules), registry, self.audit)
        return OpsPaneApp(services, Startup("dev", TEST_REGION, "en", "UTC", read_only))


@pytest.fixture
def world(tmp_path: Path, aws_config: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    aws_config.write_text(
        f"[profile dev]\nregion = {TEST_REGION}\n"
        "aws_access_key_id = testing\naws_secret_access_key = testing\n"
    )
    with mock_aws():
        found = World(tmp_path)
        monkeypatch.setattr(ChangeService, "edit", lambda s, draft: found.edit(s, draft))
        yield found


async def until(pilot: Pilot[None], condition: Callable[[], object]) -> None:
    for _ in range(400):
        await pilot.pause(0.02)
        if condition():
            await pilot.pause()  # let what the condition saw be drawn as well
            return
    raise AssertionError(f"timed out on {pilot.app.screen}")


def shows(pilot: Pilot[None], screen: type) -> Callable[[], bool]:
    """Whether the screen is in front and drawn: it is current before it has any content."""
    return lambda: (
        isinstance(pilot.app.screen, screen)
        and any(widget.region.area for widget in pilot.app.screen.query("Static"))
    )


async def ready(app: OpsPaneApp, pilot: Pilot[None]) -> None:
    await until(pilot, lambda: app.main.graph is not None and not app.main.is_loading)


def idle(app: OpsPaneApp) -> Callable[[], bool]:
    return lambda: not app._changing


def notes(app: OpsPaneApp) -> str:
    return "\n".join(note.message for note in app._notifications)


def visible(app: OpsPaneApp) -> str:
    """The text on the screen, as the terminal shows it."""
    return "\n".join(strip.text for strip in app.screen._compositor.render_strips())


def replacing(*pairs: tuple[str, str]) -> Edit:
    def edit(text: str) -> str:
        for old, new in pairs:
            assert old in text
            text = text.replace(old, new)
        return text

    return edit


def with_items(field: str, item: str) -> Edit:
    """Fill in an empty list of the spec."""

    def edit(text: str) -> str:
        changed, count = re.subn(rf"(?m)^  {field}:.*$", f"  {field}:\n    {item.rstrip()}", text)
        assert count == 1, text
        return changed

    return edit


GOOD = replacing(("Name: main", "Name: prod"), ("    Old: 1\n", ""))


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
async def test_edit_preview_confirm_apply_record(world: World, size: tuple[int, int]) -> None:
    """TUI-15, MUT-09, MUT-10, MUT-12, RES-10."""
    app = world.app()
    world.edits = [GOOD]
    async with app.run_test(size=size) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, shows(pilot, PreviewScreen))
        plan = app.screen.query_one("#preview-plan", Static)
        shown = visible(app)
        assert "+  Name: prod" in shown and "ec2:CreateTags" in shown and "DRY-RUN OK" in shown
        assert plan.size.width <= size[0]
        hints = app.screen.query_one(KeyHints)
        assert hints.region.bottom == size[1] and "Apply" in text_of(hints)

        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        await pilot.press("n")  # back to the preview
        await until(pilot, shows(pilot, PreviewScreen))
        assert world.tags == {"Name": "main", "Old": "1"} and not world.audit.exists()
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        dialog = app.screen.query_one(".dialog")
        assert dialog.region.bottom <= size[1] and dialog.region.y >= 0
        await pilot.press("y")
        await until(pilot, idle(app))

        assert world.tags == {"Name": "prod"}
        graph = app.main.graph
        assert graph is not None
        res = graph.get(ResourceKey("ec2.vpc", world.vpc_id))
        assert res is not None and res.name == "prod"
        assert "Applied" in notes(app)
    subjects = git(world.audit, "log", "--format=%s").splitlines()
    assert [subject.split("(")[0] for subject in subjects] == ["apply", "pre"]
    assert world.drafts == []


async def test_errors_are_embedded_for_the_next_round(world: World) -> None:  # MUT-05
    app = world.app()
    world.edits = [
        replacing(("Name: main", "aws:x: main")),
        replacing(("aws:x: main", "Name: prod")),
    ]
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, shows(pilot, ProblemsScreen))
        assert "managed by AWS" in text_of(app.screen.query_one("#problems", Static))
        await pilot.press("e")
        await until(pilot, shows(pilot, PreviewScreen))
        assert "managed by AWS" in world.seen[1].splitlines()[1]
        await pilot.press("escape")
        await until(pilot, idle(app))
    assert world.tags == {"Name": "main", "Old": "1"}
    (draft,) = world.drafts  # MUT-14
    assert "Name: prod" in draft.read_text() and "managed by" not in draft.read_text()


async def test_no_change_and_failing_editor(world: World) -> None:  # MUT-07, MUT-14
    app = world.app()
    world.edits = [str, lambda _text: 1]
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, lambda: "No change" in notes(app))
        await until(pilot, idle(app))
        await pilot.press("e")
        await until(pilot, lambda: "code 1" in notes(app))
        await until(pilot, idle(app))
    assert world.drafts == [] and not world.audit.exists()


async def test_stale_state_starts_again(world: World) -> None:  # MUT-06
    app = world.app()

    def edit_while_someone_else_does(text: str) -> str:
        world.tag(Other="2")
        return text.replace("Name: main", "Name: prod")

    world.edits = [edit_while_someone_else_does, GOOD]
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, shows(pilot, ConfirmScreen))
        await pilot.press("y")
        await until(pilot, shows(pilot, PreviewScreen))
        assert "Other: 2" in world.seen[1]
        await pilot.press("escape")
        await until(pilot, idle(app))
    assert len(world.drafts) == 2


async def test_protected_profile_needs_the_id(world: World) -> None:  # MUT-10, CTX-09
    app = world.app(protected=True)
    world.edits = [GOOD]
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, shows(pilot, PreviewScreen))
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        assert app.screen.query_one(".dialog").region.bottom <= 24
        await pilot.press("y", "enter")
        await until(pilot, lambda: "does not match" in notes(app))
        assert shows(pilot, ConfirmApplyScreen)() and world.tags["Name"] == "main"
        app.screen.query_one(Input).value = world.vpc_id
        await pilot.press("enter")
        await until(pilot, idle(app))
    assert world.tags == {"Name": "prod"}


async def test_read_only_and_unsupported_types(world: World) -> None:  # MUT-13, TUI-15
    app = world.app(read_only=True)
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, lambda: "Read-only" in notes(app))
    app = world.app()
    boto3.client("iam").create_instance_profile(InstanceProfileName="p")
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        app.main.select_view("iam.instance-profile")
        await pilot.press("e")
        await until(pilot, lambda: "not available here: Update" in notes(app))
    assert world.seen == []


async def test_edit_from_the_detail_screen(world: World) -> None:  # TUI-15
    app = world.app()
    world.edits = [str]
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("enter")
        await until(pilot, shows(pilot, DetailScreen))
        await pilot.press("e")
        await until(pilot, lambda: "No change" in notes(app))
        await until(pilot, idle(app))
    assert len(world.seen) == 1


async def test_edit_rules_and_targets(world: World) -> None:
    """CAT-05, MUT-08: a type with DryRun, and one without."""
    elbv2 = boto3.client("elbv2", region_name=TEST_REGION)
    arn = elbv2.create_target_group(
        Name="web", Protocol="HTTP", Port=80, VpcId=world.vpc_id, TargetType="ip"
    )["TargetGroups"][0]["TargetGroupArn"]
    (group,) = world.ec2.describe_security_groups(
        Filters=[{"Name": "vpc-id", "Values": [world.vpc_id]}]
    )["SecurityGroups"]
    rule = "- protocol: tcp\n      ports: 443\n      source: 10.0.0.0/8\n"
    world.edits = [
        with_items("ingress", rule),
        with_items("targets", "- id: 10.0.0.5\n"),
    ]
    app = world.app()
    async with app.run_test(size=(120, 40)) as pilot:
        await ready(app, pilot)
        for view, call, level in (
            ("ec2.security-group", "ec2:AuthorizeSecurityGroupIngress", "DRY-RUN OK"),
            ("elbv2.target-group", "elbv2:RegisterTargets", "PARAMS OK"),
        ):
            app.main.select_view(view)
            await pilot.pause()
            await pilot.press("e")
            await until(pilot, shows(pilot, PreviewScreen))
            assert call in visible(app) and level in visible(app)
            await pilot.press("a")
            await until(pilot, shows(pilot, ConfirmApplyScreen))
            await pilot.press("y")
            await until(pilot, idle(app))
    (group,) = world.ec2.describe_security_groups(GroupIds=[group["GroupId"]])["SecurityGroups"]
    assert [rule["FromPort"] for rule in group["IpPermissions"]] == [443]
    (target,) = elbv2.describe_target_health(TargetGroupArn=arn)["TargetHealthDescriptions"]
    assert target["Target"]["Id"] == "10.0.0.5"
    assert len(git(world.audit, "log", "--format=%s").splitlines()) == 4


def instance_state(world: World, instance: str) -> str:
    found = world.ec2.describe_instances(InstanceIds=[instance])["Reservations"]
    return str(found[0]["Instances"][0]["State"]["Name"])


async def test_create_and_delete_a_security_group(world: World) -> None:
    """TUI-15, MUT-02, MUT-10, CAT-05."""
    app = world.app()

    def fill(text: str) -> str | int:
        assert f"vpc_id: {world.vpc_id}" in text and "id:" not in text.split("spec:")[0].split()
        return replacing(
            ('group_name: ""', "group_name: web"), ('description: ""', "description: Web servers")
        )(text)

    world.edits = [
        lambda text: replacing(("tags:", "tags:\n    team: web"))(text),  # names are missing
        fill,
    ]
    async with app.run_test(size=(120, 40)) as pilot:
        await ready(app, pilot)
        app.main.select_view("ec2.security-group")
        await pilot.pause()
        await pilot.press("n")
        await until(pilot, shows(pilot, ProblemsScreen))
        assert "spec.group_name: is required" in text_of(app.screen.query_one("#problems", Static))
        await pilot.press("e")
        await until(pilot, shows(pilot, PreviewScreen))
        assert "Create web" in visible(app) and "ec2:CreateSecurityGroup" in visible(app)
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        await pilot.press("y")
        await until(pilot, idle(app))
        graph = app.main.graph
        assert graph is not None
        (group,) = [res for res in graph.resources("ec2.security-group") if res.name == "web"]
        assert group.tags == {"team": "web"}

        table = app.main.query_one(ResourceTable)
        await until(pilot, lambda: table.row_count == 2)
        while table.current_key != group.key:
            await pilot.press("down")
        await pilot.press("d")
        await until(pilot, shows(pilot, PreviewScreen))
        assert "Edit" not in text_of(app.screen.query_one(KeyHints))
        await pilot.press("e", "a")  # there is nothing to edit
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        app.screen.query_one(Input).value = group.key.id
        await pilot.press("enter")
        await until(pilot, idle(app))
        assert app.main.graph is not None and app.main.graph.get(group.key) is None
    subjects = git(world.audit, "log", "--format=%s").splitlines()
    kind = "ec2.security-group"
    assert subjects == [
        f"apply({kind}): delete {group.key.id} (web) [success]",
        f"pre({kind}): delete {group.key.id} (web)",
        f"apply({kind}): create {group.key.id} (web) [success]",
        f"pre({kind}): create (web)",
    ]


async def test_stop_and_start_an_instance(world: World) -> None:  # TUI-15, MUT-15
    subnet = world.ec2.create_subnet(VpcId=world.vpc_id, CidrBlock="10.0.0.0/24")["Subnet"]
    image = world.ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    instance = world.ec2.run_instances(
        ImageId=image, MinCount=1, MaxCount=1, SubnetId=subnet["SubnetId"]
    )["Instances"][0]["InstanceId"]
    app = world.app()
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        app.main.select_view("ec2.instance")
        await pilot.pause()
        for name, state in (("stop", "stopped"), ("start", "running")):
            await pilot.press("a")
            await until(pilot, shows(pilot, PickerScreen))
            await pilot.press(*name, "enter")
            await until(pilot, shows(pilot, PreviewScreen))
            await pilot.press("a")
            await until(pilot, shows(pilot, ConfirmApplyScreen))
            await pilot.press("y")
            await until(pilot, idle(app))
            assert instance_state(world, instance) == state
        await pilot.press("a")
        await until(pilot, shows(pilot, PickerScreen))
        await pilot.press(*"start", "enter")
        await until(pilot, lambda: "needs it to be stopped" in notes(app))
    assert world.seen == []


async def test_failed_record_applies_nothing(world: World) -> None:  # MUT-12
    app = world.app()
    world.edits = [GOOD]
    world.audit.write_text("not a directory")
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, shows(pilot, PreviewScreen))
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        await pilot.press("y")
        await until(pilot, idle(app))
        assert "Cannot write the change record" in notes(app)
    assert world.tags == {"Name": "main", "Old": "1"} and len(world.drafts) == 1


def fail_calls_to_delete_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    import botocore.client
    from botocore.exceptions import ClientError

    original = botocore.client.BaseClient._make_api_call  # type: ignore[attr-defined]

    def call(self: Any, name: str, params: dict[str, Any]) -> Any:
        if name == "DeleteTags" and not params.get("DryRun"):
            raise ClientError({"Error": {"Code": "Boom", "Message": "no luck"}}, name)
        return original(self, name, params)

    monkeypatch.setattr(botocore.client.BaseClient, "_make_api_call", call)


async def test_partial_failure_shows_every_operation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:  # MUT-11
    fail_calls_to_delete_tags(monkeypatch)
    app = world.app()
    world.edits = [GOOD]
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("e")
        await until(pilot, shows(pilot, PreviewScreen))
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        await pilot.press("y")
        await until(pilot, shows(pilot, ResultScreen))
        assert "in part" in text_of(app.screen.query_one("#result-title", Static))
        assert "no luck" in visible(app) and "failed" in visible(app)
        await pilot.press("escape")
        await until(pilot, idle(app))
    assert world.tags == {"Name": "prod", "Old": "1"}


async def test_interrupted_change_is_offered_at_the_next_start(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:  # AUD-08
    from aws_ops_pane.audit.recorder import ActiveChange

    class PowerFailureError(BaseException):
        pass

    def die(self: ActiveChange, status: ChangeStatus | None = None) -> None:
        assert self._lock is not None
        self._lock.release()
        raise PowerFailureError

    services = world.app().services
    connection = services.connect(services.find_profile("dev"), TEST_REGION, read_only=False)
    changes, graph = services.changes(connection), ResourceGraph()
    template = changes.start(ResourceKey("ec2.vpc", world.vpc_id), "update", graph)
    text = str(GOOD(template.text))
    spec, _ = check_document(text, template)
    assert spec is not None
    proposal = changes.prepare(template, spec, text, graph)
    with monkeypatch.context() as patch, pytest.raises(PowerFailureError):
        patch.setattr(ActiveChange, "complete", die)
        changes.apply(proposal, graph, lambda *_args: None)

    app = world.app()
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, shows(pilot, ConfirmScreen))
        assert world.vpc_id in text_of(app.screen.query_one("#confirm-message", Static))
        await pilot.press("y")
        await until(pilot, lambda: "Recorded in" in notes(app))
    assert git(world.audit, "log", "-1", "--format=%s").endswith("[interrupted]")


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
async def test_history_and_reuse(world: World, size: tuple[int, int]) -> None:
    """TUI-16, AUD-14, MUT-16: the same again, for the same and for another resource."""
    other = world.ec2.create_vpc(CidrBlock="10.1.0.0/16")["Vpc"]["VpcId"]
    world.ec2.create_tags(Resources=[other], Tags=[{"Key": "Name", "Value": "second"}])
    app = world.app()
    world.edits = [GOOD, str, str]
    async with app.run_test(size=size) as pilot:
        await ready(app, pilot)
        await pilot.press("H")
        await until(pilot, lambda: "No changes have been recorded" in visible(app))
        await pilot.press("escape", "e")
        await until(pilot, shows(pilot, PreviewScreen))
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        await pilot.press("y")
        await until(pilot, idle(app))

        await pilot.press("H")
        await until(pilot, shows(pilot, HistoryScreen))
        table = app.screen.query_one(DataTable)
        await until(pilot, lambda: table.row_count == 1)
        await until(pilot, lambda: "success" in visible(app))
        assert world.vpc_id in visible(app)
        assert "Reuse" in text_of(app.screen.query_one(KeyHints))
        await pilot.press("slash", *"nothing")
        await until(pilot, lambda: table.row_count == 0)
        assert "No change matches" in visible(app)
        await pilot.press("escape")
        await until(pilot, lambda: table.row_count == 1)
        await pilot.press("enter")
        await until(pilot, shows(pilot, RecordScreen))
        diff = text_of(app.screen.query_one("#record-diff", Static))
        assert '-    "Name": "main"' in diff and '+    "Name": "prod"' in diff
        assert "Name: prod" in text_of(app.screen.query_one("#record-request", Static))

        await pilot.press("u")  # the same resource
        await until(pilot, shows(pilot, PickerScreen))
        assert "same as before" in visible(app)
        await pilot.press("enter")
        await until(pilot, lambda: "No change" in notes(app))
        await until(pilot, idle(app))

        await pilot.press("H")
        await until(pilot, shows(pilot, HistoryScreen))
        await until(pilot, lambda: app.screen.query_one(DataTable).row_count == 1)
        await pilot.press("u")
        await until(pilot, shows(pilot, PickerScreen))
        await pilot.press(*"second", "enter")
        await until(pilot, shows(pilot, PreviewScreen))  # saved as it was offered
        assert "+  Name: prod" in visible(app) and other in visible(app)
        await pilot.press("a")
        await until(pilot, shows(pilot, ConfirmApplyScreen))
        await pilot.press("y")
        await until(pilot, idle(app))
    (vpc,) = world.ec2.describe_vpcs(VpcIds=[other])["Vpcs"]
    assert vpc["Tags"] == [{"Key": "Name", "Value": "prod"}]
    assert world.drafts == []


async def test_history_is_open_to_read_only_profiles(world: World) -> None:  # TUI-16, MUT-13
    services = world.app().services
    connection = services.connect(services.find_profile("dev"), TEST_REGION, read_only=False)
    changes, graph = services.changes(connection), ResourceGraph()
    template = changes.start(ResourceKey("ec2.vpc", world.vpc_id), "update", graph)
    spec, _ = check_document(str(GOOD(template.text)), template)
    assert spec is not None
    changes.apply(changes.prepare(template, spec, template.text, graph), graph, lambda *_a: None)
    app = world.app(read_only=True)
    async with app.run_test(size=(80, 24)) as pilot:
        await ready(app, pilot)
        await pilot.press("H")
        await until(pilot, shows(pilot, HistoryScreen))
        await until(pilot, lambda: app.screen.query_one(DataTable).row_count == 1)
        await pilot.press("u")
        await until(pilot, lambda: "Read-only" in notes(app))
    assert world.seen == []
