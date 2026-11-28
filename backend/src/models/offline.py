from sqlalchemy import JSON, ForeignKey, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class OfflinePackage(Base):
    """内容寻址的整数选模包：同一模型重试打包得到同一摘要，不重复建包。"""

    __tablename__ = 'offline_packages'

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    size_bytes: Mapped[int]
    content: Mapped[dict] = mapped_column(JSON)
    blob: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[str] = mapped_column(String(32))


class DeviceState(Base):
    """植毛机当前在用的选模包；换包失败或拒绝下发时保留旧版。"""

    __tablename__ = 'device_states'

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    active_digest: Mapped[str | None] = mapped_column(ForeignKey('offline_packages.digest'), nullable=True)
    active_run_id: Mapped[int | None] = mapped_column(ForeignKey('analysis_runs.id'), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(32))


class Deployment(Base):
    """一次下发尝试；request_hash 去重，相同请求重试不重复发包。"""

    __tablename__ = 'deployments'

    id: Mapped[int] = mapped_column(primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), unique=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    device_id: Mapped[str] = mapped_column(String(64), index=True)
    capacity_bytes: Mapped[int]
    package_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24))
    detail: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32))
