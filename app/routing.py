"""Model alias resolution restricted to configured provider routes."""

from app.config import ModelTarget, ProviderConfig
from app.errors import NoProviderAvailableError, UnknownModelError


class ModelRouter:
    def __init__(
        self,
        routes: dict[str, list[ModelTarget]],
        providers: dict[str, ProviderConfig],
        default_model: str = "",
    ) -> None:
        self.routes = routes
        self.providers = providers
        self.default_model = default_model

    def resolve(self, alias: str | None) -> tuple[str, list[ModelTarget]]:
        selected = alias or self.default_model
        if not selected or selected not in self.routes:
            raise UnknownModelError()
        configured = [
            target for target in self.routes[selected] if self.providers[target.provider].configured
        ]
        if not configured:
            raise NoProviderAvailableError()
        return selected, configured

    def public_models(self) -> list[str]:
        return sorted(
            alias
            for alias, targets in self.routes.items()
            if any(self.providers[target.provider].configured for target in targets)
        )
