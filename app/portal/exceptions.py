"""Safe errors for assisted portal automation."""


class PortalError(RuntimeError):
    pass


class PortalConfigurationError(PortalError):
    pass


class PortalProfileError(PortalError):
    pass


class PortalProfileInUseError(PortalProfileError):
    pass


class PortalBrowserError(PortalError):
    pass


class PortalNavigationError(PortalError):
    pass


class PortalSessionError(PortalError):
    pass


class PortalAuthenticationTimeout(PortalSessionError):
    pass


class PortalAuthenticationCancelled(PortalSessionError):
    pass
