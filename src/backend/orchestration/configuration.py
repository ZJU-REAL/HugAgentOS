"""Install database-backed configuration before loading application services."""


def register_configuration():
    from core.foundation.config.store.system_config import register_system_configuration_store
    from core.foundation.db.repository.system_configuration import SystemConfigurationStore

    register_system_configuration_store(SystemConfigurationStore())
