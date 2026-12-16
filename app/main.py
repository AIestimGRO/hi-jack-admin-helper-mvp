"""Stable application entry point for ``uvicorn app.main:app``."""
# ruff: noqa: E402

from starlette.middleware.sessions import SessionMiddleware

# Import these before extensions/main_impl bind JACKSIDE service functions.
# Base multi-release overrides load first; runtime handoff, legacy compatibility
# and reschedule cleanup extend them next. Schema migration runs after DB init.
from app.jackside_multi_issue import install_jackside_multi_issue
from app.jackside_multi_schema import ensure_multi_issue_schema
import app.jackside_multi_runtime  # noqa: E402,F401
import app.jackside_runtime_compat  # noqa: E402,F401
import app.jackside_reschedule_snapshot  # noqa: E402,F401
from app.jackside_poker_story_cleanup import apply_jackside_poker_story_cleanup
from app.referral_status_policy import apply_referral_status_policy
from app.referral_tree_visibility import apply_referral_tree_visibility_policy
from app.vault_activation_policy import apply_vault_activation_policy

# main_impl imports these service functions by name; bind product policies first.
apply_jackside_poker_story_cleanup()
apply_referral_status_policy()
apply_referral_tree_visibility_policy()

from app.account_links_hotfix import install_account_links_hotfix
from app.account_security import install_account_security
import app.admin_access_control as _admin_access_control_module  # noqa: E402
from app.admin_access_control import install_admin_access_control
from app.admin_account_lifecycle import install_admin_account_lifecycle
from app.admin_information_architecture import install_admin_information_architecture
from app.admin_telegram_unlink import install_admin_telegram_unlink
from app.admin_vault_scanner import install_admin_vault_scanner
from app.club_links_hotfix import install_club_links_hotfix
from app.db import init_db
from app.hijack_extensions import install_hijack_extensions
from app.hijack_rating_baseline import install_hijack_rating_baseline
from app.hijack_rating_paging import install_hijack_rating_paging
from app.hijack_rating_relink import install_hijack_rating_relink
from app.hijack_rating_transfer import install_hijack_rating_transfer
from app.jackside_anticheat import install_jackside_anticheat
from app.jackside_critical_hotfix import install_jackside_critical_hotfix
from app.jackside_final_outcome_only import install_jackside_final_outcome_only
from app.jackside_final_recovery import install_jackside_final_recovery
from app.jackside_rating_freshness import install_jackside_rating_freshness
from app.jackside_winner_prize import install_jackside_winner_prize
from app.legacy_jackside_copy import install_legacy_jackside_copy
from app.legal_registration import install_legal_registration
import app.main_impl as _main_impl_module  # noqa: E402
from app.main_impl import *  # noqa: F403,E402
from app.main_impl import app as _base_app  # noqa: E402
from app.main_impl import create_app as _base_create_app  # noqa: E402
from app.member_account_management import install_member_account_management
from app.miniapp_bridge import install_miniapp_bridge
from app.miniapp_link import install_member_link
from app.miniapp_browser_link_routes import install_member_page as install_browser_link_page
from app.member_host_routing import install_member_host_routing
from app.member_identity_qr import install_member_identity_qr
from app.prelaunch_data_integrity import install_prelaunch_data_integrity
from app.prelaunch_economy_compat import install_prelaunch_economy_compat
from app.prelaunch_experience import install_prelaunch_experience
from app.prelaunch_profile_privacy import install_prelaunch_profile_privacy
from app.prelaunch_profile_sharing import install_prelaunch_profile_sharing
from app.product_shell import install_product_shell
from app.profile_experience import install_profile_experience
from app.public_rating_consent_policy import install_public_rating_consent_policy
from app.pwa import install_pwa
from app.quiz_export import install_quiz_export
from app.rating_profile_links import install_rating_profile_links
from app.referral_entry_hotfix import install_referral_entry_hotfix
from app.referral_registration_integrity import install_referral_registration_integrity
from app.registration_flow_hotfix import install_registration_flow_hotfix
from app.security_journal import install_security_journal
from app.staff_admin_entry import install_staff_admin_entry
from app.staff_quiz_admin import install_staff_quiz_admin
from app.telegram_notifications import install_telegram_notifications
from app.telegram_safety_hotfix import install_telegram_safety_hotfix
from app.telegram_scheduler import install_telegram_scheduler
from app.telegram_transport import install_telegram_transport
from app.vault_audit_ui import install_vault_audit_ui
from app.ops_integration_api import install_ops_api

apply_vault_activation_policy(_main_impl_module, _admin_access_control_module)


def _session_middleware_outermost(application):
    """Keep request.session available to extension middleware."""
    for index, middleware in enumerate(application.user_middleware):
        if middleware.cls is SessionMiddleware:
            if index:
                application.user_middleware.insert(
                    0, application.user_middleware.pop(index)
                )
            application.middleware_stack = None
            break
    return application


def _install_extensions(application):
    application = install_product_shell(application)
    application = install_pwa(application)
    application = install_account_security(application)
    application = install_member_account_management(application)
    application = install_member_identity_qr(application)
    application = install_admin_account_lifecycle(application)
    application = install_admin_telegram_unlink(application)
    application = install_security_journal(application)
    # The base lifespan initializes the DB at startup, while extensions are
    # installed during app import. init_db is additive/idempotent, so expose the
    # base tables before the legal extension adds its own foreign keys/triggers.
    init_db(application.state.settings.db_path)
    application = install_telegram_notifications(application)
    application = install_telegram_transport(application)
    application = install_telegram_scheduler(application)
    application = install_telegram_safety_hotfix(application)
    # Historic JACKSIDE used UNIQUE(issue_date). Migrate that single constraint
    # before extensions install triggers; IDs, child FKs and all rows are kept.
    ensure_multi_issue_schema(application.state.settings.db_path)
    application = install_jackside_critical_hotfix(application)
    application = install_jackside_final_outcome_only(application)
    application = install_jackside_final_recovery(application)
    application = install_legal_registration(application)
    application = install_registration_flow_hotfix(application)
    application = install_public_rating_consent_policy(application)
    application = install_hijack_extensions(application)
    application = install_hijack_rating_relink(application)
    application = install_hijack_rating_baseline(application)
    application = install_hijack_rating_paging(application)
    application = install_hijack_rating_transfer(application)
    application = install_rating_profile_links(application)
    application = install_profile_experience(application)
    application = install_prelaunch_experience(application)
    application = install_club_links_hotfix(application)
    application = install_account_links_hotfix(application)
    application = install_quiz_export(application)
    application = install_prelaunch_economy_compat(application)
    application = install_prelaunch_profile_sharing(application)
    application = install_prelaunch_profile_privacy(application)
    application = install_prelaunch_data_integrity(application)
    application = install_jackside_rating_freshness(application)
    application = install_referral_registration_integrity(application)
    application = install_referral_entry_hotfix(application)
    application = install_jackside_multi_issue(application)
    application = install_jackside_winner_prize(application)
    application = install_jackside_anticheat(application)
    application = install_legacy_jackside_copy(application)
    application = install_staff_quiz_admin(application)
    application = install_admin_information_architecture(application)
    application = install_admin_access_control(application)
    application = install_staff_admin_entry(application)
    application = install_member_host_routing(application)
    application = install_admin_vault_scanner(application)
    application = install_vault_audit_ui(application)
    application = install_member_link(application)
    application = install_browser_link_page(application)
    application = install_miniapp_bridge(application)
    return install_ops_api(_session_middleware_outermost(application))


def create_app(settings=None):
    return _install_extensions(_base_create_app(settings))


app = _install_extensions(_base_app)
