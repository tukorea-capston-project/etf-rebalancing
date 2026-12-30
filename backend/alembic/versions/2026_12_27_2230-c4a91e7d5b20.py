"""집계 전에 0으로 받은 순자산총액 비우기

KRX는 가장 최근 영업일의 순자산총액을 0으로 준다. 빈 값으로 바꾸고 그날을 다시 받게 한다.

Revision ID: c4a91e7d5b20
Revises: 8dbfac6d038a
Create Date: 2026-12-27 22:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4a91e7d5b20"
down_revision: str | Sequence[str] | None = "8dbfac6d038a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        "UPDATE price_collection_log SET all_etfs_saved = false WHERE trade_date IN "
        "(SELECT trade_date FROM etf_daily_price WHERE net_assets = 0)"
    )
    op.execute("UPDATE etf_daily_price SET net_assets = NULL WHERE net_assets = 0")


def downgrade() -> None:
    """Downgrade schema."""
    # 값을 비우고 다시 받게 한 것뿐이라 되돌릴 것이 없다
