"""The main screen: sidebar, table, filter, breadcrumb (docs/specs/03-tui-ux.md)."""

from collections.abc import Sequence
from dataclasses import replace
from typing import ClassVar

from textual import events
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import Screen
from textual.widgets import DataTable, Input, OptionList, Static

from aws_ops_pane.aws.context import AwsContext
from aws_ops_pane.config.state import ViewPrefs
from aws_ops_pane.core.adapter import ColumnDef
from aws_ops_pane.core.graph import LoadState, LoadStatus, ResourceGraph
from aws_ops_pane.core.i18n import t
from aws_ops_pane.core.model import ResourceKey
from aws_ops_pane.core.mutator import CREATE
from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.view import SortDirection, ViewDef
from aws_ops_pane.tui import markdown
from aws_ops_pane.tui.nav import NavStack, RelatedFilter, ViewState
from aws_ops_pane.tui.rows import Row, build_rows, filter_rows, sort_rows, visible_columns
from aws_ops_pane.tui.screens.columns import ColumnsScreen, search_text
from aws_ops_pane.tui.screens.detail import (
    ChangeRequest,
    DetailScreen,
    EnrichFn,
    JumpRequest,
    resource_json,
)
from aws_ops_pane.tui.screens.dialogs import PickerItem, PickerScreen
from aws_ops_pane.tui.widgets.bars import ContextBar, KeyHints
from aws_ops_pane.tui.widgets.resource_table import SORT_MARK, ResourceTable
from aws_ops_pane.tui.widgets.sidebar import Sidebar, SidebarPane

BREADCRUMB_SEPARATOR = " \u203a "
_SIDEBAR_WIDTH = 26
_NARROW = 100
"""Below this terminal width the sidebar is folded (TUI-11)."""
_JUMP_SEPARATOR = "|"


class MainScreen(Screen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        # Finding things, arranging the view, changing things. The keys of the app follow.
        Binding("enter", "detail", "action.detail", key_display="Enter"),
        Binding("slash", "filter", "action.filter", key_display="/"),
        Binding("r", "related", "action.related"),
        Binding("escape", "back", "action.back", key_display="Esc"),
        Binding("y", "copy", "action.copy"),
        Binding("s", "sort", "action.sort"),
        Binding("c", "columns", "action.columns"),
        Binding("b", "toggle_sidebar", "action.sidebar"),
        Binding("e", "change('update')", "action.edit"),
        Binding("a", "change('')", "action.actions"),
        Binding("n", "change('create')", "action.new"),
        Binding("d", "change('delete')", "action.delete"),
        Binding("h,left", "go_left", "action.left", key_display="← h", show=False),
        Binding("l,right", "go_right", "action.right", key_display="→ l", show=False),
        Binding("tab", "app.focus_next", "action.focus_next", key_display="Tab", show=False),
    ]

    class SidebarToggled(Message):
        """The user folded or unfolded the sidebar on a wide terminal."""

        def __init__(self, collapsed: bool) -> None:
            super().__init__()
            self.collapsed = collapsed

    class CopyRequested(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class ChangeRequested(Message):
        """``key`` is the selected resource. An empty action asks which one."""

        def __init__(self, action: str, type_id: str, key: ResourceKey | None) -> None:
            super().__init__()
            self.action = action
            self.type_id = type_id
            self.key = key

    class ViewPrefsChanged(Message):
        """The user chose other columns or another order for a view."""

        def __init__(self, view_id: str, prefs: ViewPrefs) -> None:
            super().__init__()
            self.view_id = view_id
            self.prefs = prefs

    def __init__(
        self,
        views: Sequence[ViewDef],
        registry: AdapterRegistry,
        extra_bindings: Sequence[BindingType] = (),
    ) -> None:
        super().__init__()
        self._views = {view.id: view for view in views}
        self._registry = registry
        self._extra_bindings = list(extra_bindings)
        self._nav = NavStack()
        self._graph: ResourceGraph | None = None
        self._aws_context: AwsContext | None = None
        self._status: dict[str, LoadStatus] = {}
        self._loading = False
        self.enrich: EnrichFn | None = None
        """Fetches the lazy details of a resource. Set by the app; runs on a worker thread."""
        self.sidebar_collapsed = False
        """The user's choice for wide terminals. Set before mounting to restore it."""
        self.view_prefs: dict[str, ViewPrefs] = {}
        """Columns and order the user chose, by view. Set before mounting to restore them."""
        self._rows: list[Row] = []
        """What the table shows, untruncated."""
        self._sidebar_overlay = False

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        yield ContextBar(id="context-bar")
        with Horizontal(id="body"):
            yield SidebarPane(id="sidebar-pane")
            with Vertical(id="content"):
                with Horizontal(id="summary"):
                    yield Static("", id="breadcrumb", markup=False)
                    yield Static("", id="count", markup=False)
                yield Input(placeholder=t("filter.placeholder"), id="filter-input")
                yield ResourceTable(id="table")
                yield Static("", id="table-message", markup=False)
        yield KeyHints(id="key-hints")

    def on_mount(self) -> None:
        self.query_one(Sidebar).set_views(list(self._views.values()))
        self.query_one(KeyHints).show([*self.BINDINGS, *self._extra_bindings])
        self.query_one(ResourceTable).focus()
        self._layout_sidebar()
        self._render_view()

    def on_resize(self, _event: events.Resize) -> None:
        self._layout_sidebar()
        self.call_after_refresh(self._render_view)

    @property
    def _filter_input(self) -> Input:
        return self.query_one("#filter-input", Input)

    # ------------------------------------------------------------------ sidebar

    @property
    def _narrow(self) -> bool:
        return self.app.size.width < _NARROW

    def _layout_sidebar(self) -> None:
        """Show, fold or overlay the sidebar depending on the terminal width (TUI-11)."""
        folded = self._narrow or self.sidebar_collapsed
        if not folded:
            self._sidebar_overlay = False
        visible = self._sidebar_overlay or not folded
        pane = self.query_one(SidebarPane)
        if not visible and pane.has_focus_within:
            self.query_one(ResourceTable).focus()
        pane.set_class(not visible, "collapsed")
        pane.set_class(folded, "overlay")

    def _close_overlay(self) -> None:
        if self._sidebar_overlay:
            self._sidebar_overlay = False
            self._layout_sidebar()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        pane = self.query_one(SidebarPane)
        if pane not in event.widget.ancestors:
            pane.clear_filter()
            self._close_overlay()
            self._sync_sidebar()

    def action_go_left(self) -> None:
        """From the table to the sidebar, which is shown for the moment if folded (TUI-19)."""
        table = self.query_one(ResourceTable)
        if not table.has_focus:
            raise SkipAction
        if table.scroll_x > 0:
            table.action_scroll_left()
            return
        if not self.query_one(SidebarPane).display:
            self._sidebar_overlay = True
            self._layout_sidebar()
        self.query_one(Sidebar).focus()

    def action_go_right(self) -> None:
        """From the sidebar into the highlighted view (TUI-19)."""
        table, sidebar = self.query_one(ResourceTable), self.query_one(Sidebar)
        if table.has_focus and table.allow_horizontal_scroll:
            table.action_scroll_right()
        if not sidebar.has_focus:
            return
        option, state = sidebar.highlighted_option, self._nav.current
        if option is not None and option.id and state is not None and option.id != state.view_id:
            self.select_view(option.id)
        else:
            table.focus()

    def action_toggle_sidebar(self) -> None:
        if self._narrow:
            self._sidebar_overlay = not self._sidebar_overlay
            self._layout_sidebar()
            if self._sidebar_overlay:
                self.query_one(Sidebar).focus()
            return
        self._sidebar_overlay = False
        self.sidebar_collapsed = not self.sidebar_collapsed
        self._layout_sidebar()
        self.call_after_refresh(self._render_view)
        self.post_message(self.SidebarToggled(self.sidebar_collapsed))

    # ------------------------------------------------------------------ state from the app

    @property
    def nav(self) -> NavStack:
        return self._nav

    @property
    def graph(self) -> ResourceGraph | None:
        return self._graph

    @property
    def is_loading(self) -> bool:
        return self._loading

    def set_context(self, context: AwsContext | None) -> None:
        self._aws_context = context
        self._update_context_bar()

    @property
    def views(self) -> tuple[ViewDef, ...]:
        return tuple(self._views.values())

    def relabel(self) -> None:
        """Redraw every text after the language or the time zone changed (I18N-06, I18N-09)."""
        self._filter_input.placeholder = t("filter.placeholder")
        self.query_one(Sidebar).set_views(self.views)
        self.query_one(KeyHints).show([*self.BINDINGS, *self._extra_bindings])
        self._sync_sidebar()
        self._update_context_bar()
        self._render_view()

    def clear_graph(self) -> None:
        """Forget everything about the previous context (CTX-08)."""
        self._graph = None
        self._nav.clear()
        self._status = {}
        self._loading = False
        self.query_one(Sidebar).reset_status()
        self._filter_input.value = ""
        self._render_view()

    def begin_load(self) -> None:
        self._loading = True
        self._update_context_bar()
        self._render_view()

    def end_load(self) -> None:
        self._loading = False
        self._update_context_bar()
        self._render_view()

    def update_status(self, type_id: str, status: LoadStatus) -> None:
        self._status[type_id] = status
        self.query_one(Sidebar).set_status(type_id, status)

    def set_graph(self, graph: ResourceGraph) -> None:
        """Swap in a complete graph, keeping view, filter, sort and cursor (RES-08)."""
        self._graph = graph
        self._loading = False
        self._nav.update_related(self._refresh_related)
        for view in self._views.values():
            self.update_status(view.row_type, graph.status(view.row_type))
        if self._nav.current is None and self._views:
            first = next(iter(self._views.values()))
            self._nav.reset(ViewState(first.id, sort=self._saved_sort(first)))
        self._update_context_bar()
        self._sync_sidebar()
        self._render_view()

    # ------------------------------------------------------------------ rendering

    def _update_context_bar(self) -> None:
        self.query_one(ContextBar).show(self._aws_context, loading=self._loading)

    def _available_width(self) -> int:
        width = self.query_one(ResourceTable).size.width
        if width > 0:
            return width
        sidebar = 0 if self._narrow or self.sidebar_collapsed else _SIDEBAR_WIDTH
        return max(self.app.size.width - sidebar, 20)

    def _breadcrumb(self) -> str:
        parts: list[str] = []
        for state in self._nav.states():
            if state.related is None:
                parts.append(t(self._views[state.view_id].title))
            else:
                parts += [state.related.origin_label, t(f"rel.{state.related.relation}")]
        return BREADCRUMB_SEPARATOR.join(parts)

    def _render_view(self) -> None:
        table = self.query_one(ResourceTable)
        state = self._nav.current
        self.query_one("#breadcrumb", Static).update(self._breadcrumb())
        filter_input = self._filter_input
        filter_input.set_class(
            filter_input.has_focus or bool(state and state.filter_text), "active"
        )
        if state is None:
            table.clear(columns=True)
            self.query_one("#count", Static).update("")
            self._show_message(t("status.loading") if self._loading else t("context.none"))
            return

        view = self._views[state.view_id]
        status = self._status.get(view.row_type, LoadStatus())
        shown = total = hidden = 0
        if self._graph is None:
            table.clear(columns=True)
        else:
            columns = self._columns(view)
            sort = self._effective_sort(view, state)
            only = state.related.keys if state.related is not None else None
            all_rows = build_rows(view, self._graph, columns, only)
            rows = sort_rows(filter_rows(all_rows, state.filter_text), columns, sort)
            self._rows = rows
            table.show(columns, rows, sort, self._available_width(), state.cursor)
            shown, total, hidden = len(rows), len(all_rows), table.hidden_columns
        count = f"{shown} / {total}"
        if hidden:
            count += f"  {t('table.hidden_columns', count=hidden)}"
        self.query_one("#count", Static).update(count)

        if status.state in (LoadState.DENIED, LoadState.ERROR):
            self._show_message(status.message)
        elif self._graph is None:
            self._show_message(t("status.loading"))
        elif shown == 0:
            self._show_message(t("table.no_match") if state.filter_text else t("table.empty"))
        else:
            self._show_message("")

    def _show_message(self, text: str) -> None:
        message = self.query_one("#table-message", Static)
        message.update(text)
        message.set_class(bool(text), "visible")

    def _sync_sidebar(self) -> None:
        state = self._nav.current
        if state is None:
            return
        self.query_one(Sidebar).mark(state.view_id)

    def _sync_filter_input(self) -> None:
        state = self._nav.current
        self._filter_input.value = state.filter_text if state is not None else ""

    def _after_navigation(self) -> None:
        self._sync_filter_input()
        self._sync_sidebar()
        self._render_view()
        self.query_one(ResourceTable).focus()

    # ------------------------------------------------------------------ events

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        view_id = event.option.id
        if view_id is None or view_id not in self._views:
            return
        event.stop()
        self.select_view(view_id)

    def select_view(self, view_id: str) -> None:
        self.query_one(SidebarPane).clear_filter()
        view = self._views[view_id]
        self._nav.reset(ViewState(view.id, sort=self._saved_sort(view)))
        self._after_navigation()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        state = self._nav.current
        key = self.query_one(ResourceTable).current_key
        if state is not None and key is not None and state.cursor != key:
            self._nav.replace_current(replace(state, cursor=key))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.action_detail()

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        """Clicking a header sorts by it; clicking again reverses (TUI-02)."""
        if event.column_key.value is not None:
            self._sort_by(event.column_key.value)

    # ------------------------------------------------------------------ view preferences

    def _columns(self, view: ViewDef) -> tuple[ColumnDef, ...]:
        prefs = self.view_prefs.get(view.id)
        return visible_columns(view, prefs.columns if prefs else None)

    def _saved_sort(self, view: ViewDef) -> tuple[str, SortDirection] | None:
        prefs = self.view_prefs.get(view.id)
        if prefs is None or prefs.sort is None or view.column(prefs.sort[0]) is None:
            return view.default_sort
        return (prefs.sort[0], "desc" if prefs.sort[1] == "desc" else "asc")

    def _effective_sort(self, view: ViewDef, state: ViewState) -> tuple[str, SortDirection] | None:
        """The order of ``state``, unless its column has been hidden since."""
        shown = {column.key for column in self._columns(view)}
        return state.sort if state.sort and state.sort[0] in shown else view.default_sort

    def _change_prefs(self, view: ViewDef, **changes: object) -> None:
        prefs = self.view_prefs.get(view.id, ViewPrefs()).model_copy(update=changes)
        self.view_prefs[view.id] = prefs
        self.post_message(self.ViewPrefsChanged(view.id, prefs))
        self._render_view()

    def _sort_by(self, key: str) -> None:
        state = self._nav.current
        if state is None:
            return
        view = self._views[state.view_id]
        ascending_now = self._effective_sort(view, state) == (key, "asc")
        sort: tuple[str, SortDirection] = (key, "desc" if ascending_now else "asc")
        self._nav.replace_current(replace(state, sort=sort))
        self._change_prefs(view, sort=sort)

    def action_sort(self) -> None:
        state = self._nav.current
        if state is None:
            return
        view = self._views[state.view_id]
        current = self._effective_sort(view, state)
        items = [
            PickerItem(
                column.key,
                t(column.label)
                + (SORT_MARK[current[1]] if current and current[0] == column.key else ""),
                search=search_text(column),
            )
            for column in self._columns(view)
        ]

        def chosen(key: str | None) -> None:
            if key is not None:
                self._sort_by(key)

        self.app.push_screen(PickerScreen(t("dialog.sort"), items), chosen)

    def action_columns(self) -> None:
        state = self._nav.current
        if state is None:
            return
        view = self._views[state.view_id]

        def chosen(keys: tuple[str, ...] | None) -> None:
            if keys is None:
                return
            default = tuple(column.key for column in visible_columns(view))
            self._change_prefs(view, columns=None if keys == default else list(keys))

        shown = {column.key for column in self._columns(view)}
        self.app.push_screen(ColumnsScreen(view.columns, shown), chosen)

    # ------------------------------------------------------------------ copying

    def action_copy(self) -> None:
        """Offer the texts that can be copied for the current row (TUI-10)."""
        state = self._nav.current
        key = self.query_one(ResourceTable).current_key
        res = self._graph.get(key) if self._graph is not None and key is not None else None
        row = next((row for row in self._rows if row.key == key), None)
        if state is None or res is None or row is None:
            self.app.notify(t("table.empty"))
            return
        headers = [t(column.label) for column in self._columns(self._views[state.view_id])]
        names = (t("copy.item"), t("copy.value"))
        texts = {
            "table": markdown.table(headers, [item.cells for item in self._rows]),
            "row": markdown.table(names, list(zip(headers, row.cells, strict=True))),
            "id": res.key.id,
            "arn": res.arn or "",
            "json": resource_json(res),
        }
        arn = t("copy.arn", value=res.arn) if res.arn else t("copy.no_arn")
        items = [
            PickerItem("table", t("copy.table", count=len(self._rows)), search="table"),
            PickerItem("row", t("copy.row"), search="row"),
            PickerItem("id", t("copy.id", value=res.key.id), search="id"),
            PickerItem("arn", arn, search="arn", disabled=not res.arn),
            PickerItem("json", t("copy.json"), search="json"),
        ]

        def chosen(item_id: str | None) -> None:
            if item_id is not None:
                self.post_message(self.CopyRequested(texts[item_id]))

        self.app.push_screen(PickerScreen(t("copy.title"), items), chosen)

    def on_input_changed(self, event: Input.Changed) -> None:
        state = self._nav.current
        if state is None or event.value == state.filter_text:
            return
        self._nav.replace_current(replace(state, filter_text=event.value))
        self._render_view()

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self.query_one(ResourceTable).focus()
        self._render_view()

    # ------------------------------------------------------------------ actions

    def action_filter(self) -> None:
        """Narrow what has the focus: the resource types or the rows (TUI-04, TUI-20)."""
        pane = self.query_one(SidebarPane)
        if pane.has_focus_within:
            pane.start_filter()
            return
        if self._nav.current is None:
            return
        filter_input = self._filter_input
        filter_input.add_class("active")
        filter_input.focus()

    def action_back(self) -> None:
        """Esc: leave the filter or the overlay, then go back one step (TUI-07)."""
        pane = self.query_one(SidebarPane)
        if pane.filtering:
            pane.clear_filter()
            self.query_one(Sidebar).focus()
            self._sync_sidebar()
            return
        if self._sidebar_overlay:
            self._close_overlay()
            return
        state = self._nav.current
        filter_input = self._filter_input
        if state is not None and (filter_input.has_focus or state.filter_text):
            self._nav.replace_current(replace(state, filter_text=""))
            filter_input.value = ""
            self.query_one(ResourceTable).focus()
            self._render_view()
            return
        if self._nav.pop() is not None:
            self._after_navigation()

    def action_detail(self) -> None:
        key = self.query_one(ResourceTable).current_key
        if key is None or self._graph is None:
            return
        res = self._graph.get(key)
        adapter = self._registry.get(key.type_id)
        if res is None or adapter is None:
            return
        jumpable = frozenset(view.row_type for view in self._views.values())
        screen = DetailScreen(
            res,
            adapter,
            self._graph,
            jumpable,
            self.enrich,
        )
        self.app.push_screen(screen, self._on_detail_closed)

    def _on_detail_closed(self, request: JumpRequest | ChangeRequest | None) -> None:
        if isinstance(request, ChangeRequest):
            key = request.key
            self.post_message(self.ChangeRequested(request.action, key.type_id, key))
        elif request is not None:
            self.jump(request)

    def action_change(self, action: str) -> None:
        """Change the selected resource, or create one of the same type (TUI-15)."""
        key = self.query_one(ResourceTable).current_key
        state = self._nav.current
        if state is not None and (key is not None or action == CREATE):
            type_id = self._views[state.view_id].row_type
            self.post_message(self.ChangeRequested(action, type_id, key))

    def action_related(self) -> None:
        key = self.query_one(ResourceTable).current_key
        if key is None or self._graph is None:
            return
        items = self._related_items(key)
        if not items:
            self.app.notify(t("related.none"))
            return
        title = t("related.title", name=self._graph.display_name(key))

        def chosen(item_id: str | None) -> None:
            if item_id is not None:
                relation, type_id = item_id.split(_JUMP_SEPARATOR, 1)
                self.jump(JumpRequest(key, relation, type_id))

        self.app.push_screen(PickerScreen(title, items), chosen)

    def _related_items(self, key: ResourceKey) -> list[PickerItem]:
        assert self._graph is not None
        items: list[PickerItem] = []
        for relation, refs in sorted(self._graph.refs(key).items()):
            for type_id in dict.fromkeys(ref.key.type_id for ref in refs):
                members = self._graph.by_name(ref for ref in refs if ref.key.type_id == type_id)
                resolved = [ref for ref in members if ref.resolved]
                names = ", ".join(self._graph.display_name(ref.key) for ref in members)
                label = f"{t(f'rel.{relation}')} ({len(members)})  {names}"
                jumpable = bool(resolved) and self._view_for(type_id) is not None
                if not jumpable:
                    label += f"  {t('related.unresolved')}"
                items.append(
                    PickerItem(
                        id=f"{relation}{_JUMP_SEPARATOR}{type_id}",
                        label=label,
                        search=relation,
                        disabled=not jumpable,
                    )
                )
        return items

    @staticmethod
    def _related_keys(
        graph: ResourceGraph, origin: ResourceKey, relation: str, type_id: str
    ) -> frozenset[ResourceKey]:
        return frozenset(
            ref.key
            for ref in graph.refs(origin).get(relation, ())
            if ref.resolved and ref.key.type_id == type_id
        )

    def _refresh_related(self, state: ViewState, related: RelatedFilter) -> RelatedFilter:
        """Follow the relation again in the new graph (TUI-06, RES-08)."""
        graph, origin = self._graph, related.origin
        if graph is None or not graph.is_loaded(origin.type_id):
            return related
        type_id = self._views[state.view_id].row_type
        label = graph.display_name(origin) if graph.get(origin) else related.origin_label
        keys = self._related_keys(graph, origin, related.relation, type_id)
        return replace(related, origin_label=label, keys=keys)

    def _view_for(self, type_id: str) -> ViewDef | None:
        return self._views.get(type_id)

    def jump(self, request: JumpRequest) -> None:
        """Open the related resources, remembering where we came from (TUI-06, TUI-07)."""
        if self._graph is None:
            return
        view = self._view_for(request.type_id)
        keys = self._related_keys(self._graph, request.origin, request.relation, request.type_id)
        if view is None or not keys:
            self.app.notify(t("related.none"))
            return
        related = RelatedFilter(
            origin=request.origin,
            origin_label=self._graph.display_name(request.origin),
            relation=request.relation,
            keys=keys,
        )
        focus = request.focus if request.focus in keys else None
        if focus is None and len(keys) == 1:
            focus = next(iter(keys))
        self._nav.push(
            ViewState(view.id, related=related, sort=self._saved_sort(view), cursor=focus)
        )
        self._after_navigation()
