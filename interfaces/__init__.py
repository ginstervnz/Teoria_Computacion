"""
Capas de presentación desacopladas (interfaz web Streamlit y CLI interactiva).

Ambas interfaces delegan el 100% del parseo, verificación formal, persistencia MySQL,
ejecución de órdenes y diagnóstico operativo en `WorkflowEngine`, sin contener SQL.
"""
