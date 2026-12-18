"""Community edition disables external knowledge retrieval."""

RETRIEVE_TOTAL_TIMEOUT_SECONDS = 60


class DatasetRetrievalTimeoutError(TimeoutError):
    pass


class DatasetRetrievalUnavailableError(RuntimeError):
    pass


async def retrieve_dataset_content_async(*args, **kwargs) -> list:
    return []


def list_external_datasets(**kwargs) -> list:
    return []


__all__ = [
    "DatasetRetrievalTimeoutError",
    "DatasetRetrievalUnavailableError",
    "RETRIEVE_TOTAL_TIMEOUT_SECONDS",
    "list_external_datasets",
    "retrieve_dataset_content_async",
]
