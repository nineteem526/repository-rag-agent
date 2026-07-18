"""Repository retrieval error types with stable tool-facing codes."""


class RepositoryRetrievalError(RuntimeError):
    code = "repository_retrieval_error"


class IndexNotBuiltError(RepositoryRetrievalError):
    code = "repository_index_not_built"


class RetrievalDisabledError(RepositoryRetrievalError):
    code = "repository_retrieval_disabled"


class RetrievalBusyError(RepositoryRetrievalError):
    code = "repository_retrieval_busy"


class RetrievalPathError(RepositoryRetrievalError):
    code = "repository_path_escape"
