"""The schedules port's real adapter: the EventBridge rules of the busy jobs
(running searches, building Proposals, sending alerts).

The stack gives the rule names to the chat and the search picks job in
TRAVEL_SCOUT_BUSY_RULES, comma-separated. The daily search picks rule is never
one of them. Errors name the EventBridge error code.
"""

from travel_scout.ports import SchedulesError

BUSY_RULES_VARIABLE = "TRAVEL_SCOUT_BUSY_RULES"


def rule_names(value: str | None) -> tuple[str, ...]:
    """The rule names from TRAVEL_SCOUT_BUSY_RULES's comma-separated value."""
    return tuple(name.strip() for name in (value or "").split(",") if name.strip())


class EventBridgeSchedules:
    def __init__(self, names: tuple[str, ...], *, client=None):
        self._names = tuple(names)
        self._client = client

    def turn_on(self) -> None:
        self._each("enable_rule")

    def turn_off(self) -> None:
        self._each("disable_rule")

    def _each(self, call: str) -> None:
        if not self._names:
            raise SchedulesError(f"No rule names are configured ({BUSY_RULES_VARIABLE}).")
        from botocore.exceptions import BotoCoreError, ClientError

        for name in self._names:
            try:
                getattr(self._events(), call)(Name=name)
            except ClientError as e:
                code = e.response.get("Error", {}).get("Code", "unknown error")
                raise SchedulesError(f"{call} on {name} failed ({code}).") from None
            except BotoCoreError as e:
                raise SchedulesError(f"{call} on {name} failed ({type(e).__name__}).") from None

    def _events(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("events")
        return self._client
