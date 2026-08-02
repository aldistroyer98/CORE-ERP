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

CATALOG_VIEW_PERMISSIONS = (
    "catalog.view_productcategory",
    "catalog.view_brand",
    "catalog.view_unitofmeasure",
    "catalog.view_product",
)
CATALOG_MANAGE_PERMISSIONS = CATALOG_VIEW_PERMISSIONS + (
    "catalog.add_productcategory",
    "catalog.change_productcategory",
    "catalog.add_brand",
    "catalog.change_brand",
    "catalog.add_unitofmeasure",
    "catalog.change_unitofmeasure",
    "catalog.add_product",
    "catalog.change_product",
)
CUSTOMER_VIEW_PERMISSIONS = (
    "customers.view_customer",
    "customers.view_customercontact",
    "customers.view_customeraddress",
)
CUSTOMER_MANAGE_PERMISSIONS = CUSTOMER_VIEW_PERMISSIONS + (
    "customers.add_customer",
    "customers.change_customer",
    "customers.add_customercontact",
    "customers.change_customercontact",
    "customers.add_customeraddress",
    "customers.change_customeraddress",
)
WAREHOUSE_VIEW_PERMISSIONS = (
    "warehouses.view_warehouse",
    "warehouses.view_warehouselocation",
)
WAREHOUSE_MANAGE_PERMISSIONS = WAREHOUSE_VIEW_PERMISSIONS + (
    "warehouses.add_warehouse",
    "warehouses.change_warehouse",
    "warehouses.add_warehouselocation",
    "warehouses.change_warehouselocation",
)
INVENTORY_VIEW_PERMISSION = "inventory.view_stock"
INVENTORY_LEDGER_PERMISSION = "inventory.view_stock_ledger"
INVENTORY_CREATE_PERMISSION = "inventory.create_stock_movement"
INVENTORY_POST_PERMISSION = "inventory.post_stock_movement"
INVENTORY_ADJUST_PERMISSION = "inventory.perform_stock_adjustment"
INVENTORY_REVERSE_PERMISSION = "inventory.reverse_stock_movement"
INVENTORY_AUDIT_PERMISSION = "inventory.view_inventory_audit"
INVENTORY_ALL_PERMISSIONS = (
    INVENTORY_VIEW_PERMISSION,
    INVENTORY_LEDGER_PERMISSION,
    INVENTORY_CREATE_PERMISSION,
    INVENTORY_POST_PERMISSION,
    INVENTORY_ADJUST_PERMISSION,
    INVENTORY_REVERSE_PERMISSION,
    INVENTORY_AUDIT_PERMISSION,
)
TRACEABILITY_BATCH_VIEW_PERMISSION = "traceability.view_batch_traceability"
TRACEABILITY_BATCH_MANAGE_PERMISSION = "traceability.manage_batches"
TRACEABILITY_SERIAL_VIEW_PERMISSION = "traceability.view_serial_traceability"
TRACEABILITY_SERIAL_MANAGE_PERMISSION = "traceability.manage_serial_numbers"
TRACEABILITY_FEFO_PERMISSION = "traceability.view_fefo"
TRACEABILITY_INSPECTION_VIEW_PERMISSION = "traceability.view_qualityinspection"
TRACEABILITY_INSPECTION_CREATE_PERMISSION = "traceability.create_quality_inspection"
TRACEABILITY_INSPECTION_POST_PERMISSION = "traceability.post_quality_inspection"
TRACEABILITY_INSPECTION_REVERSE_PERMISSION = "traceability.reverse_quality_inspection"
TRACEABILITY_EXPIRY_PERMISSION = "traceability.process_expired_batches"
TRACEABILITY_AUDIT_PERMISSION = "traceability.view_traceability_audit"
TRACEABILITY_ALL_PERMISSIONS = (
    TRACEABILITY_BATCH_VIEW_PERMISSION,
    TRACEABILITY_BATCH_MANAGE_PERMISSION,
    TRACEABILITY_SERIAL_VIEW_PERMISSION,
    TRACEABILITY_SERIAL_MANAGE_PERMISSION,
    TRACEABILITY_FEFO_PERMISSION,
    TRACEABILITY_INSPECTION_VIEW_PERMISSION,
    TRACEABILITY_INSPECTION_CREATE_PERMISSION,
    TRACEABILITY_INSPECTION_POST_PERMISSION,
    TRACEABILITY_INSPECTION_REVERSE_PERMISSION,
    TRACEABILITY_EXPIRY_PERMISSION,
    TRACEABILITY_AUDIT_PERMISSION,
)
ORDER_CREATE_PERMISSION = "orders.create_commercial_request"
ORDER_VIEW_OWN_PERMISSION = "orders.view_own_commercial_request"
ORDER_VIEW_ALL_PERMISSION = "orders.view_all_commercial_requests"
ORDER_VIEW_APPROVED_PERMISSION = "orders.view_approved_commercial_requests"
ORDER_EDIT_OWN_PERMISSION = "orders.edit_own_commercial_request"
ORDER_SUBMIT_PERMISSION = "orders.submit_commercial_request"
ORDER_ASSIGN_PERMISSION = "orders.assign_commercial_request"
ORDER_REVIEW_PERMISSION = "orders.review_commercial_request"
ORDER_APPROVE_PERMISSION = "orders.approve_commercial_request"
ORDER_REJECT_PERMISSION = "orders.reject_commercial_request"
ORDER_CANCEL_PERMISSION = "orders.cancel_commercial_request"
ORDER_AVAILABILITY_PERMISSION = "orders.view_commercial_request_availability"
ORDER_AUDIT_PERMISSION = "orders.view_commercial_request_audit"
ORDER_ALL_PERMISSIONS = (
    "orders.view_commercialrequest",
    "orders.view_commercialrequestline",
    "orders.view_commercialrequeststatushistory",
    ORDER_CREATE_PERMISSION,
    ORDER_VIEW_OWN_PERMISSION,
    ORDER_VIEW_ALL_PERMISSION,
    ORDER_VIEW_APPROVED_PERMISSION,
    ORDER_EDIT_OWN_PERMISSION,
    ORDER_SUBMIT_PERMISSION,
    ORDER_ASSIGN_PERMISSION,
    ORDER_REVIEW_PERMISSION,
    ORDER_APPROVE_PERMISSION,
    ORDER_REJECT_PERMISSION,
    ORDER_CANCEL_PERMISSION,
    ORDER_AVAILABILITY_PERMISSION,
    ORDER_AUDIT_PERMISSION,
)
RESERVATION_PREVIEW_PERMISSION = "reservations.preview_stock_reservation"
RESERVATION_CREATE_PERMISSION = "reservations.create_stock_reservation"
RESERVATION_PARTIAL_PERMISSION = "reservations.create_partial_stock_reservation"
RESERVATION_TOP_UP_PERMISSION = "reservations.top_up_stock_reservation"
RESERVATION_RELEASE_PERMISSION = "reservations.release_stock_reservation"
RESERVATION_EXPIRY_PERMISSION = "reservations.process_expired_stock_reservations"
RESERVATION_VIEW_ALL_PERMISSION = "reservations.view_all_stock_reservations"
RESERVATION_VIEW_OWN_PERMISSION = "reservations.view_own_stock_reservation"
RESERVATION_LEDGER_PERMISSION = "reservations.view_reservation_ledger"
RESERVATION_AUDIT_PERMISSION = "reservations.view_reservation_audit"
RESERVATION_ALL_PERMISSIONS = (
    "reservations.view_stockreservation",
    "reservations.view_stockreservationline",
    "reservations.view_stockreservationallocation",
    "reservations.view_reservationledgerentry",
    RESERVATION_PREVIEW_PERMISSION,
    RESERVATION_CREATE_PERMISSION,
    RESERVATION_PARTIAL_PERMISSION,
    RESERVATION_TOP_UP_PERMISSION,
    RESERVATION_RELEASE_PERMISSION,
    RESERVATION_EXPIRY_PERMISSION,
    RESERVATION_VIEW_ALL_PERMISSION,
    RESERVATION_VIEW_OWN_PERMISSION,
    RESERVATION_LEDGER_PERMISSION,
    RESERVATION_AUDIT_PERMISSION,
)

ROLE_PERMISSIONS = {
    SYSTEM_ADMIN_ROLE: (
        "users.manage_users",
        "users.assign_roles",
        *CATALOG_MANAGE_PERMISSIONS,
        *CUSTOMER_MANAGE_PERMISSIONS,
        *WAREHOUSE_MANAGE_PERMISSIONS,
        *INVENTORY_ALL_PERMISSIONS,
        *TRACEABILITY_ALL_PERMISSIONS,
        *ORDER_ALL_PERMISSIONS,
        *RESERVATION_ALL_PERMISSIONS,
        "audit.view_master_data_audit",
    ),
    SALES_ADVISOR_ROLE: (
        *CATALOG_VIEW_PERMISSIONS,
        *CUSTOMER_VIEW_PERMISSIONS,
        INVENTORY_VIEW_PERMISSION,
        TRACEABILITY_BATCH_VIEW_PERMISSION,
        TRACEABILITY_FEFO_PERMISSION,
        "orders.view_commercialrequest",
        ORDER_CREATE_PERMISSION,
        ORDER_VIEW_OWN_PERMISSION,
        ORDER_EDIT_OWN_PERMISSION,
        ORDER_SUBMIT_PERMISSION,
        ORDER_CANCEL_PERMISSION,
        ORDER_AVAILABILITY_PERMISSION,
        RESERVATION_VIEW_OWN_PERMISSION,
    ),
    SALES_OPERATOR_ROLE: (
        *CATALOG_VIEW_PERMISSIONS,
        *CUSTOMER_MANAGE_PERMISSIONS,
        INVENTORY_VIEW_PERMISSION,
        TRACEABILITY_BATCH_VIEW_PERMISSION,
        *ORDER_ALL_PERMISSIONS,
        RESERVATION_VIEW_ALL_PERMISSION,
        RESERVATION_PREVIEW_PERMISSION,
    ),
    WAREHOUSE_OPERATOR_ROLE: (
        *CATALOG_VIEW_PERMISSIONS,
        *WAREHOUSE_VIEW_PERMISSIONS,
        INVENTORY_VIEW_PERMISSION,
        INVENTORY_LEDGER_PERMISSION,
        INVENTORY_CREATE_PERMISSION,
        INVENTORY_POST_PERMISSION,
        TRACEABILITY_BATCH_VIEW_PERMISSION,
        TRACEABILITY_BATCH_MANAGE_PERMISSION,
        TRACEABILITY_SERIAL_VIEW_PERMISSION,
        TRACEABILITY_SERIAL_MANAGE_PERMISSION,
        TRACEABILITY_FEFO_PERMISSION,
        TRACEABILITY_INSPECTION_VIEW_PERMISSION,
        TRACEABILITY_INSPECTION_CREATE_PERMISSION,
        "orders.view_commercialrequest",
        ORDER_VIEW_APPROVED_PERMISSION,
        RESERVATION_VIEW_ALL_PERMISSION,
        RESERVATION_PREVIEW_PERMISSION,
        RESERVATION_CREATE_PERMISSION,
        RESERVATION_PARTIAL_PERMISSION,
        RESERVATION_TOP_UP_PERMISSION,
        RESERVATION_LEDGER_PERMISSION,
    ),
    WAREHOUSE_MANAGER_ROLE: (
        *CATALOG_MANAGE_PERMISSIONS,
        *WAREHOUSE_MANAGE_PERMISSIONS,
        *INVENTORY_ALL_PERMISSIONS,
        *TRACEABILITY_ALL_PERMISSIONS,
        "orders.view_commercialrequest",
        ORDER_VIEW_APPROVED_PERMISSION,
        ORDER_AVAILABILITY_PERMISSION,
        *RESERVATION_ALL_PERMISSIONS,
    ),
    QUALITY_ROLE: (
        *CATALOG_VIEW_PERMISSIONS,
        *WAREHOUSE_VIEW_PERMISSIONS,
        INVENTORY_VIEW_PERMISSION,
        INVENTORY_LEDGER_PERMISSION,
        *TRACEABILITY_ALL_PERMISSIONS,
        RESERVATION_VIEW_ALL_PERMISSION,
        RESERVATION_LEDGER_PERMISSION,
    ),
    AUDITOR_ROLE: (
        "users.view_security_audit",
        "audit.view_master_data_audit",
        *CATALOG_VIEW_PERMISSIONS,
        *CUSTOMER_VIEW_PERMISSIONS,
        *WAREHOUSE_VIEW_PERMISSIONS,
        INVENTORY_VIEW_PERMISSION,
        INVENTORY_LEDGER_PERMISSION,
        INVENTORY_AUDIT_PERMISSION,
        TRACEABILITY_BATCH_VIEW_PERMISSION,
        TRACEABILITY_SERIAL_VIEW_PERMISSION,
        TRACEABILITY_INSPECTION_VIEW_PERMISSION,
        TRACEABILITY_AUDIT_PERMISSION,
        "orders.view_commercialrequest",
        ORDER_VIEW_ALL_PERMISSION,
        ORDER_VIEW_APPROVED_PERMISSION,
        ORDER_AUDIT_PERMISSION,
        RESERVATION_VIEW_ALL_PERMISSION,
        RESERVATION_LEDGER_PERMISSION,
        RESERVATION_AUDIT_PERMISSION,
    ),
}
