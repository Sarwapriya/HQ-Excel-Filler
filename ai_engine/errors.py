"""Provider failures. str(error) is always safe and suitable to show to the user."""


class AIProviderError(Exception):
    pass


class ConfigurationError(AIProviderError):
    """A setting or credential is missing or unusable."""


class ContractNotVerifiedError(AIProviderError):
    """The provider's API documentation has not been implemented yet."""


class AuthenticationError(AIProviderError):
    """Invalid token, or unauthorized request (401)."""


class TokenExpiredError(AuthenticationError):
    pass


class ForbiddenError(AIProviderError):
    pass


class EndpointNotFoundError(AIProviderError):
    pass


class UnsupportedModelError(AIProviderError):
    pass


class UnsupportedRequestError(AIProviderError):
    pass


class RateLimitError(AIProviderError):
    pass


class RequestTimeoutError(AIProviderError):
    pass


class NetworkError(AIProviderError):
    pass


class InvalidResponseError(AIProviderError):
    pass


class ServiceUnavailableError(AIProviderError):
    pass
