"""Domain failures with stable, sanitized client-facing representations."""


class ProxyError(Exception):
    status_code = 502
    error_type = "proxy_error"
    code = "proxy_error"
    public_message = "The proxy could not complete the request."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.public_message)


class UnknownModelError(ProxyError):
    status_code = 404
    error_type = "invalid_request_error"
    code = "unknown_model"
    public_message = "The requested model is not configured."


class UnsupportedFeatureError(ProxyError):
    status_code = 400
    error_type = "invalid_request_error"
    code = "unsupported_feature"
    public_message = "The requested feature is not supported by this proxy."


class NoProviderAvailableError(ProxyError):
    status_code = 503
    error_type = "server_error"
    code = "no_provider_available"
    public_message = "No configured provider is currently available."


class AllProvidersFailedError(ProxyError):
    status_code = 502
    error_type = "upstream_error"
    code = "all_providers_failed"
    public_message = "All configured upstream providers failed."


class UpstreamTimeoutError(AllProvidersFailedError):
    status_code = 504
    code = "upstream_timeout"
    public_message = "The upstream request exceeded its time limit."


class ProxyOverloadedError(ProxyError):
    status_code = 503
    error_type = "server_error"
    code = "proxy_overloaded"
    public_message = "The proxy is currently overloaded; retry later."
