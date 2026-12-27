"""`/api/v1` 業務 API（規格書 6.1 Base URL）。各模組 router 在這裡掛上。"""

from fastapi import APIRouter

from app.api.v1 import (
    agents,
    ai,
    ai_task_admin,
    ai_task_controls,
    ai_tasks,
    app_releases,
    applications,
    audit_logs,
    auth,
    automation,
    automation_flows,
    code_services,
    conversations,
    dashboard,
    departments,
    integrations,
    knowledge,
    me,
    notification_delivery,
    notifications,
    ops_alerts,
    ops_backups,
    ops_incidents,
    ops_maintenance,
    ops_overview,
    ops_reports,
    ops_rules,
    project_documents,
    projects,
    releases,
    roles,
    security,
    service_proxy,
    sso,
    users,
)

router = APIRouter(prefix="/api/v1")
router.include_router(auth.router)
router.include_router(sso.router)
router.include_router(dashboard.router)
router.include_router(me.router)
router.include_router(projects.router)
router.include_router(conversations.router)
router.include_router(users.router)
router.include_router(departments.router)
router.include_router(roles.router)
router.include_router(audit_logs.router)
router.include_router(integrations.router)
router.include_router(ai.router)
router.include_router(ai_tasks.router)
router.include_router(ai_task_admin.router)
router.include_router(ai_task_controls.router)
router.include_router(project_documents.router)
router.include_router(agents.router)
router.include_router(applications.router)
router.include_router(app_releases.router)
router.include_router(releases.router)
router.include_router(code_services.router)
router.include_router(security.router)
router.include_router(service_proxy.router)
router.include_router(ops_backups.router)
router.include_router(ops_alerts.router)
router.include_router(ops_incidents.router)
router.include_router(ops_maintenance.router)
router.include_router(ops_rules.router)
router.include_router(ops_overview.router)
router.include_router(ops_reports.router)
router.include_router(notifications.router)
router.include_router(automation.router)
router.include_router(knowledge.router)
router.include_router(automation_flows.router)
router.include_router(notification_delivery.router)
