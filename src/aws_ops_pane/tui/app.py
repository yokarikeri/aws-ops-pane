"""The Textual application: context switching, login, loading (docs/design.md §4.1)."""

import logging
import shlex
from collections.abc import Callable
from functools import partial
from typing import Any, ClassVar
from zoneinfo import available_timezones

from textual import work
from textual.app import App, SuspendNotSupported
from textual.binding import Binding, BindingType
from textual.worker import get_current_worker

from aws_ops_pane.audit.record import ChangeRecord
from aws_ops_pane.aws.context import AwsContext, LoginCommand, ProfileInfo, account_text
from aws_ops_pane.config.startup import Startup
from aws_ops_pane.config.state import AppState
from aws_ops_pane.core import i18n, timefmt
from aws_ops_pane.core.errors import AppError, AuthExpiredError, LoadCancelledError
from aws_ops_pane.core.graph import LoadStatus, ResourceGraph
from aws_ops_pane.core.i18n import english, t
from aws_ops_pane.core.model import Resource, ResourceKey
from aws_ops_pane.core.mutator import CREATE, DELETE, UPDATE
from aws_ops_pane.mutation.document import Request
from aws_ops_pane.mutation.executor import Outcome
from aws_ops_pane.mutation.service import ChangeService
from aws_ops_pane.tui.change_flow import ChangeFlow
from aws_ops_pane.tui.screens.dialogs import ConfirmScreen, HelpScreen, PickerItem, PickerScreen
from aws_ops_pane.tui.screens.history import HistoryScreen
from aws_ops_pane.tui.screens.main import MainScreen
from aws_ops_pane.tui.services import Connection, Services
from aws_ops_pane.tui.widgets.bars import described, key_label, region_name
from aws_ops_pane.tui.widgets.panes import RowTable
from aws_ops_pane.views import all_views

log = logging.getLogger(__name__)

_MAIN_ONLY_ACTIONS = frozenset({"refresh", "pick_context", "history", "help", "quit", "palette"})

_NOT_IN_PALETTE = frozenset({"palette", "back"})


class OpsPaneApp(App[None]):
    CSS_PATH = "styles/app.tcss"
    TITLE = "aws-ops-pane"
    ENABLE_COMMAND_PALETTE = False

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("H", "history", "action.history"),
        Binding("p", "pick_context", "action.context"),
        Binding("ctrl+r", "refresh", "action.refresh", key_display="^R"),
        Binding("ctrl+p", "palette", "action.palette", key_display="^P"),
        Binding("question_mark", "help", "action.help", key_display="?"),
        Binding("q", "quit", "action.quit"),
    ]

    def __init__(self, services: Services, startup: Startup) -> None:
        super().__init__()
        self.services = services
        self._startup = startup
        self._main = MainScreen(
            all_views(services.registry), services.registry, extra_bindings=self.BINDINGS
        )
        self._main.enrich = self._enrich
        self._connection: Connection | None = None
        self._last_load: tuple[AwsContext, ResourceGraph] | None = None
        """The last complete graph, whose global types survive a region switch."""
        self._generation = 0
        self._changing = False
        self._declined_recoveries: set[str] = set()

    # ------------------------------------------------------------------ lifecycle

    def on_mount(self) -> None:
        theme = self.services.settings.ui.theme
        if theme in self.available_themes:
            self.theme = theme
        else:
            log.warning("unknown theme in the config file: %s", theme)
        state = self.services.load_state()
        self._main.sidebar_collapsed = state.ui.sidebar_collapsed
        self._main.view_prefs = dict(state.views)
        self.push_screen(self._main)
        self.call_after_refresh(self._start)

    def _start(self) -> None:
        if self._startup.profile:
            self.open_context(self._startup.profile, self._startup.region)
        else:
            self.action_pick_context()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """App-level keys act on the main screen only, never underneath a dialog."""
        return action not in _MAIN_ONLY_ACTIONS or self.screen is self._main

    @property
    def main(self) -> MainScreen:
        return self._main

    @property
    def connection(self) -> Connection | None:
        return self._connection

    def _ui(self, callback: Callable[..., Any], *args: Any) -> None:
        """Run ``callback`` on the UI thread, unless this worker has been cancelled."""
        if not get_current_worker().is_cancelled:
            self.call_from_thread(callback, *args)

    # ------------------------------------------------------------------ context

    def open_context(self, profile_name: str, region: str | None) -> None:
        """Switch to a profile and region: identify, then load (CTX-04, CTX-08)."""
        self._generation += 1
        self._connection = None
        self.workers.cancel_group(self, "load")
        self._main.clear_graph()
        self._main.set_context(None)
        self._main.begin_load()
        self._connect(profile_name, region, self._generation)

    @work(thread=True, exclusive=True, group="context")
    def _connect(self, profile_name: str, region: str | None, generation: int) -> None:
        try:
            profile = self.services.find_profile(profile_name)
        except AppError as exc:
            self._ui(self._connect_failed, str(exc), generation)
            return
        chosen = region or profile.region
        if chosen is None:
            self._ui(self._choose_region, profile)
            return
        try:
            connection = self.services.connect(profile, chosen, read_only=self._startup.read_only)
        except AuthExpiredError:
            self._ui(self._offer_login, profile, chosen)
        except AppError as exc:
            self._ui(self._connect_failed, str(exc), generation)
        else:
            self._ui(self._connected, connection, generation)

    def _connect_failed(self, message: str, generation: int) -> None:
        if generation != self._generation:
            return
        log.warning("cannot open context: %s", message)
        self._main.end_load()
        self.notify(message, title=t("error.connect"), severity="error", timeout=10, markup=False)

    def _connected(self, connection: Connection, generation: int) -> None:
        if generation != self._generation:
            return
        self._connection = connection
        self._main.set_context(connection.context)

        def remember(state: AppState) -> None:
            state.last_context.profile = connection.context.profile
            state.last_context.region = connection.context.region

        self._update_state(remember)
        previous = None
        if self._last_load is not None:
            context, graph = self._last_load
            if context.same_caller(connection.context) and (
                context.region != connection.context.region
            ):
                previous = graph
        self._load(connection, generation, previous)
        self._recover(connection)

    def _update_state(self, change: Callable[[AppState], None]) -> None:
        """Read, change and write the state file. Failing to save is not fatal (CFG-04)."""
        state = self.services.load_state()
        change(state)
        try:
            self.services.save_state(state)
        except OSError as exc:
            log.warning("cannot save state: %s", exc)

    def on_main_screen_sidebar_toggled(self, event: MainScreen.SidebarToggled) -> None:
        def remember(state: AppState) -> None:
            state.ui.sidebar_collapsed = event.collapsed

        self._update_state(remember)

    def on_main_screen_view_prefs_changed(self, event: MainScreen.ViewPrefsChanged) -> None:
        def remember(state: AppState) -> None:
            state.views[event.view_id] = event.prefs

        self._update_state(remember)

    # ------------------------------------------------------------------ copying (TUI-10)

    def on_main_screen_copy_requested(self, event: MainScreen.CopyRequested) -> None:
        self._copy(event.text)

    @work(thread=True, exclusive=True, group="copy")
    def _copy(self, text: str) -> None:
        try:
            command = self.services.copy_text(text)
        except AppError as exc:
            message = t("copy.failed", message=str(exc))
            self.call_from_thread(self.notify, message, severity="error")
            return
        if command is None:
            self.call_from_thread(self.copy_to_clipboard, text)
        done = t("copy.done_osc52") if command is None else t("copy.done")
        self.call_from_thread(self.notify, done)

    # ------------------------------------------------------------------ loading

    @work(thread=True, exclusive=True, group="load")
    def _load(
        self, connection: Connection, generation: int, previous: ResourceGraph | None = None
    ) -> None:
        worker = get_current_worker()

        def on_status(type_id: str, status: LoadStatus) -> None:
            self._ui(self._status_changed, type_id, status, generation)

        try:
            graph = self.services.load(connection, on_status, lambda: worker.is_cancelled, previous)
        except LoadCancelledError:
            return
        except AuthExpiredError:
            self._ui(self._session_expired_while_loading, connection, generation)
        except AppError as exc:
            self._ui(self._load_failed, str(exc), generation)
        else:
            self._ui(self._loaded, graph, connection.context, generation)

    def _status_changed(self, type_id: str, status: LoadStatus, generation: int) -> None:
        if generation == self._generation:
            self._main.update_status(type_id, status)

    def _loaded(self, graph: ResourceGraph, context: AwsContext, generation: int) -> None:
        if generation == self._generation:
            self._last_load = (context, graph)
            self._main.set_graph(graph)

    def _load_failed(self, message: str, generation: int) -> None:
        if generation != self._generation:
            return
        log.warning("load failed: %s", message)
        self._main.end_load()
        self.notify(message, title=t("error.load"), severity="error", timeout=10, markup=False)

    def _session_expired_while_loading(self, connection: Connection, generation: int) -> None:
        if generation != self._generation:
            return
        self._main.end_load()
        try:
            profile = self.services.find_profile(connection.context.profile)
        except AppError as exc:
            self._connect_failed(str(exc), generation)
            return
        self._offer_login(profile, connection.context.region)

    def _enrich(self, res: Resource) -> dict[str, Any]:
        """Called from the detail screen's worker thread."""
        if self._connection is None:
            raise AppError(t("context.none"))
        return self.services.enrich(self._connection, res)

    def action_refresh(self) -> None:
        """Reload the current context. The old graph stays visible until done (RES-08)."""
        if self._connection is None:
            return
        self._main.begin_load()
        self._load(self._connection, self._generation)

    # ------------------------------------------------------------------ changes (TUI-15)

    def on_main_screen_change_requested(self, event: MainScreen.ChangeRequested) -> None:
        connection, graph = self._connection, self._main.graph
        if connection is None or graph is None or self._changing:
            return
        adapter = self.services.registry.get(event.type_id)
        actions = (
            adapter.mutator.actions if adapter is not None and adapter.mutator else frozenset()
        )
        own = sorted(actions - {CREATE, UPDATE, DELETE})
        reason = None
        if connection.context.read_only:
            reason = t("mutation.read_only_context")
        elif event.action not in actions and not (own and not event.action):
            title = t(adapter.title) if adapter is not None else event.type_id
            action = t(f"action.on.{event.action or 'actions'}")
            reason = t("mutation.unsupported", type=title, action=action)
        if reason is not None:
            self.notify(reason, severity="warning", markup=False)
            return
        if event.action:
            self._start_change(connection, graph, event.action, event.type_id, event.key)
            return

        def chosen(action: str | None) -> None:
            if action is not None and connection is self._connection:
                self._start_change(connection, graph, action, event.type_id, event.key)

        items = [PickerItem(action, t(f"action.on.{action}")) for action in own]
        assert event.key is not None
        title = t("picker.action", name=graph.display_name(event.key))
        self.push_screen(PickerScreen(title, items), chosen)

    def _start_change(
        self,
        connection: Connection,
        graph: ResourceGraph,
        action: str,
        type_id: str,
        key: ResourceKey | None,
        request: Request | None = None,
    ) -> None:
        if not self._changing:
            self._changing = True
            self._change(connection, graph, action, type_id, key, request)

    @work(group="change")
    async def _change(
        self,
        connection: Connection,
        graph: ResourceGraph,
        action: str,
        type_id: str,
        key: ResourceKey | None,
        request: Request | None,
    ) -> None:
        try:
            flow = ChangeFlow(self, self.services.changes(connection), graph)
            outcome = await flow.run(action, type_id, key, request)
            if outcome is not None:
                self._show_changed(connection, outcome)
                await flow.report(outcome)
        except AuthExpiredError:
            self._session_expired_while_loading(connection, self._generation)
        except AppError as exc:
            log.warning("change failed: %s", exc)
            self.notify(
                str(exc), title=t("change.not_applied"), severity="error", timeout=15, markup=False
            )
        finally:
            self._changing = False

    def _show_changed(self, connection: Connection, outcome: Outcome) -> None:
        """Put the state after the change into the graph, or reload if that is not safe."""
        graph = self._main.graph
        if connection is not self._connection or graph is None:
            return
        if outcome.after is None or self._main.is_loading:
            self.action_refresh()  # a load that is under way may have read the old state
            return
        keys, found = outcome.record.scope_keys, outcome.after.values()
        self._loaded(
            graph.patched(keys, found, self.services.registry.relations_for),
            connection.context,
            self._generation,
        )

    @work(group="recovery", exclusive=True)
    async def _recover(self, connection: Connection) -> None:
        """Changes that a crash left without a result (AUD-08)."""
        try:
            changes = self.services.changes(connection)
            await ChangeFlow(self, changes, ResourceGraph()).recover(self._declined_recoveries)
        except AppError as exc:
            log.warning("cannot check for interrupted changes: %s", exc)
            self.notify(str(exc), severity="warning", timeout=10, markup=False)

    # ------------------------------------------------------------------ history (TUI-16)

    def action_history(self) -> None:
        connection = self._connection
        if connection is None:
            return
        changes = self.services.changes(connection)

        def chosen(record: ChangeRecord | None) -> None:
            if record is not None and connection is self._connection:
                self._reuse(connection, changes, record)

        self.push_screen(HistoryScreen(changes), chosen)

    def _reuse(self, connection: Connection, changes: ChangeService, record: ChangeRecord) -> None:
        """Ask for the same again, for this or another resource (MUT-16)."""
        graph = self._main.graph
        try:
            if connection.context.read_only:
                raise AppError(t("mutation.read_only_context"))
            if graph is None:
                raise AppError(t("status.loading"))
            request = changes.recorded_request(record, graph)
        except AppError as exc:
            self.notify(str(exc), severity="warning", markup=False)
            return
        if request.action == CREATE:
            self._start_change(connection, graph, CREATE, request.kind, None, request)
            return

        def chosen(target: str | None) -> None:
            if target is not None and connection is self._connection:
                key = ResourceKey(request.kind, target)
                self._start_change(connection, graph, request.action, key.type_id, key, request)

        same = ResourceKey(request.kind, request.target_id)
        others = [res.key for res in graph.resources(request.kind) if res.key != same]
        others.sort(key=lambda key: graph.display_name(key).casefold())
        keys = [same, *others] if graph.get(same) is not None else others
        items = [
            PickerItem(key.id, f"{graph.display_name(key)}  {key.id}{mark}")
            for key in keys
            for mark in (f"  ({t('history.same_target')})" if key == same else "",)
        ]
        title = t("picker.reuse", action=t(f"action.on.{request.action}"))
        self.push_screen(PickerScreen(title, items), chosen)

    # ------------------------------------------------------------------ login

    def _offer_login(self, profile: ProfileInfo, region: str) -> None:
        """The session has expired: offer to run the login command (CTX-06)."""
        self._main.end_load()
        command = self.services.login_command(profile)
        if command is None:
            self.notify(
                t("auth.expired_manual", profile=profile.name),
                title=t("auth.expired"),
                severity="error",
                timeout=15,
                markup=False,
            )
            return

        def answered(yes: bool | None) -> None:
            if yes:
                self._login(profile, region, command)
            else:
                self.notify(t("auth.not_logged_in"), severity="warning", markup=False)

        message = t("auth.expired_confirm", command=shlex.join(command.argv))
        self.push_screen(ConfirmScreen(message), answered)

    def _login(self, profile: ProfileInfo, region: str, command: LoginCommand) -> None:
        try:
            with self.suspend():
                code = self.services.run_login(command)
        except SuspendNotSupported:
            code = self.services.run_login(command)
        if code == 0:
            self.open_context(profile.name, region)
        else:
            self.notify(
                t("auth.login_failed", code=code), severity="error", timeout=10, markup=False
            )

    # ------------------------------------------------------------------ pickers

    def action_pick_context(self) -> None:
        """Choose a profile, then a region (CTX-01, CTX-02)."""
        profiles = self.services.list_profiles()
        if not profiles:
            self.notify(t("context.no_profiles"), severity="error", timeout=15, markup=False)
            return
        by_name = {profile.name: profile for profile in profiles}

        def chosen(name: str | None) -> None:
            if name is not None:
                self._choose_region(by_name[name])

        items = [PickerItem(profile.name, self._profile_label(profile)) for profile in profiles]
        self.push_screen(PickerScreen(t("picker.profile"), items), chosen)

    def _profile_label(self, profile: ProfileInfo) -> str:
        account = profile.account_id
        if account:
            account = account_text(account, self.services.settings.account_name(account))
        session = f"[{profile.sso_session}]" if profile.sso_session else None
        parts = [profile.name, account, profile.role_name, profile.region, session]
        return "  ".join(part for part in parts if part)

    def _choose_region(self, profile: ProfileInfo) -> None:
        self._main.end_load()
        self._list_regions(profile)

    @work(thread=True, exclusive=True, group="regions")
    def _list_regions(self, profile: ProfileInfo) -> None:
        regions = self.services.list_regions(profile)
        self._ui(self._show_region_picker, profile, regions)

    def _show_region_picker(self, profile: ProfileInfo, regions: list[str]) -> None:
        def chosen(region: str | None) -> None:
            if region is not None:
                self.open_context(profile.name, region)

        width = max(map(len, regions), default=0)
        items = [
            PickerItem(region, f"{region:{width}}  {name}", search=english(f"region.{region}"))
            if (name := region_name(region)) != region
            else PickerItem(region, region)
            for region in regions
        ]
        title = t("picker.region", profile=profile.name)
        self.push_screen(PickerScreen(title, items), chosen)

    # ------------------------------------------------------------------ command palette

    def action_palette(self) -> None:
        """Everything reachable without knowing its key (TUI-12)."""
        commands: dict[str, Callable[[], object]] = {}
        items: list[PickerItem] = []

        def add(item_id: str, label: str, search: str, run: Callable[[], object]) -> None:
            commands[item_id] = run
            items.append(PickerItem(item_id, label, search=search))

        for view in self._main.views:
            label = t("action.go_to", view=t(view.title))
            search = f"{english(view.title)} {view.id}"
            add(f"view:{view.id}", label, search, partial(self._main.select_view, view.id))
        for owner, bindings in ((self._main, MainScreen.BINDINGS), (self, self.BINDINGS)):
            for binding in described(bindings):
                if binding.show and binding.action not in _NOT_IN_PALETTE:
                    label = f"{t(binding.description)}  ({key_label(binding)})"
                    run = partial(owner.run_action, binding.action)
                    add(f"action:{binding.action}", label, english(binding.description), run)
        for key, action in (
            ("action.language", self._pick_language),
            ("action.timezone", self._pick_timezone),
        ):
            add(key, t(key), english(key), action)

        def chosen(item_id: str | None) -> None:
            if item_id is not None:
                self.call_later(commands[item_id])

        self.push_screen(PickerScreen(t("action.palette"), items), chosen)

    def _pick_language(self) -> None:
        def chosen(lang: str | None) -> None:
            if lang is None:
                return
            i18n.set_language(lang)
            self._main.relabel()

            def remember(state: AppState) -> None:
                state.ui.language = lang

            self._update_state(remember)

        items = [
            PickerItem(lang, i18n.lookup("app.language", lang) or lang, search=lang)
            for lang in i18n.available_languages()
        ]
        self.push_screen(PickerScreen(t("picker.language"), items), chosen)

    def _pick_timezone(self) -> None:
        def chosen(name: str | None) -> None:
            if name is None:
                return
            timefmt.set_timezone(name)
            self._main.relabel()

            def remember(state: AppState) -> None:
                state.ui.timezone = name

            self._update_state(remember)

        zones = sorted(available_timezones() - {"UTC", "localtime"})
        items = [PickerItem(name, name) for name in (timefmt.LOCAL, "UTC", *zones)]
        self.push_screen(PickerScreen(t("picker.timezone"), items), chosen)

    # ------------------------------------------------------------------ help

    def action_help(self) -> None:
        bindings = [
            *described(MainScreen.BINDINGS),
            *described(RowTable.BINDINGS),
            *described(self.BINDINGS),
        ]
        entries = [(key_label(binding), t(binding.description)) for binding in bindings]
        self.push_screen(HelpScreen(entries))
