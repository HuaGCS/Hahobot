from markupsafe import Markup

from hahobot.gateway.http import _default_heartbeat_snapshot, _render_status_page
from hahobot.gateway.runtime_status import GatewayRuntimeStatusTracker
from hahobot.star_office import StarOfficeStatusTracker
from hahobot.utils.html_templates import render_html_template


def test_gateway_html_templates_render_from_package() -> None:
    admin_html = render_html_template(
        "gateway/admin/login.html",
        title="Admin Login",
        brand="hahobot",
        heading_text="Admin Login",
        lang="en",
        config_path="/tmp/config.json",
        workspace="/tmp/workspace",
        admin_meta_config_label="Config",
        admin_meta_workspace_label="Workspace",
        language_switch_html=Markup(""),
        nav_html=Markup(""),
        notices_html=Markup(""),
        missing_key=False,
        form_only=False,
        next_path="/admin",
        auth_key_label="Auth key",
        submit_label="Sign in",
        login_feature_items_html=Markup("<li>Config</li><li>Commands</li><li>Personas</li>"),
    )
    status_html = _render_status_page(
        workspace=None,
        runtime_snapshot=GatewayRuntimeStatusTracker().snapshot(
            StarOfficeStatusTracker().snapshot()
        ),
        heartbeat_snapshot=_default_heartbeat_snapshot(),
        language="zh",
        admin_enabled=True,
        webui_enabled=True,
    )

    assert "<!doctype html>" in admin_html.lower()
    assert "Admin Login" in admin_html
    assert "hahobot gateway status" in status_html
    assert "运行状态页" in status_html
    assert 'id="status-uptime-kpi"' in status_html
    assert "font-variant-numeric: tabular-nums" in status_html
    assert "--accent: #0a84ff" in status_html
    assert "backdrop-filter: blur(28px)" in status_html
    assert "prefers-reduced-transparency" in status_html
    assert "@view-transition" not in status_html
    assert 'href="/app"' in status_html
    assert 'href="/app/settings"' in status_html
