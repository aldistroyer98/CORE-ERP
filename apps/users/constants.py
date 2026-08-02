SYSTEM_ADMIN_ROLE = "Administrador del sistema"
SALES_ADVISOR_ROLE = "Asesor comercial"
SALES_OPERATOR_ROLE = "Operador comercial"
WAREHOUSE_OPERATOR_ROLE = "Operador de almacén"
WAREHOUSE_MANAGER_ROLE = "Jefe de almacén"
QUALITY_ROLE = "Calidad"
AUDITOR_ROLE = "Auditor"

CANONICAL_ROLES = (
    SYSTEM_ADMIN_ROLE,
    SALES_ADVISOR_ROLE,
    SALES_OPERATOR_ROLE,
    WAREHOUSE_OPERATOR_ROLE,
    WAREHOUSE_MANAGER_ROLE,
    QUALITY_ROLE,
    AUDITOR_ROLE,
)

ROLE_PERMISSION_CODENAMES = {
    SYSTEM_ADMIN_ROLE: ("manage_users", "assign_roles"),
    AUDITOR_ROLE: ("view_security_audit",),
}
