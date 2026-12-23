class ShopError(Exception):
    """Something the person can understand and act on. The text is shown to them as it is."""


class ConfigError(Exception):
    """The settings are wrong and the bot can't start. The text says what to change."""
