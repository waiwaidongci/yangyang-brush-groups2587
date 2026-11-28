from enum import StrEnum


class Role(StrEnum):
    ADMIN = 'admin'
    ANALYST = 'analyst'
    VIEWER = 'viewer'


class RunStatus(StrEnum):
    COMPLETED = 'completed'
    FAILED = 'failed'


class Decision(StrEnum):
    APPROVED = 'approved'
    REJECTED = 'rejected'


class DeploymentStatus(StrEnum):
    DEPLOYED = 'deployed'
    ALREADY_ACTIVE = 'already_active'
    REJECTED_CAPACITY = 'rejected_capacity'
    NO_QUALIFIED_PACKAGE = 'no_qualified_package'
    SWAP_FAILED = 'swap_failed'
