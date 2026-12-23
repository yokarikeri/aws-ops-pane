"""Composite views: tables whose columns walk several relations (docs/specs, 02 §3.8)."""

from collections.abc import Callable

from aws_ops_pane.core.registry import AdapterRegistry
from aws_ops_pane.core.view import ViewDef, default_views
from aws_ops_pane.views.alb_routing import alb_routing

COMPOSITE_VIEWS: tuple[Callable[[AdapterRegistry], ViewDef | None], ...] = (alb_routing,)


def all_views(registry: AdapterRegistry) -> tuple[ViewDef, ...]:
    """Every view, grouped by category; composite views close their group."""
    composite = [view for build in COMPOSITE_VIEWS if (view := build(registry)) is not None]
    views = [*default_views(registry), *composite]
    categories = list(dict.fromkeys(view.category for view in views))
    return tuple(sorted(views, key=lambda view: categories.index(view.category)))
