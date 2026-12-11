"""Data access for the admin_accounts table (11 Dec 2026): the admins, separate from the research users."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.models import AdminAccount


class AdminAccountRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, admin_id: int) -> AdminAccount | None:
        return await self.session.get(AdminAccount, admin_id)

    async def get_by_email(self, email: str) -> AdminAccount | None:
        return await self.session.scalar(select(AdminAccount).where(AdminAccount.email == email.strip().lower()))

    async def create(self, email: str, password_hash: str) -> AdminAccount:
        account = AdminAccount(email=email.strip().lower(), password_hash=password_hash)
        self.session.add(account)
        await self.session.flush()
        await self.session.refresh(account)          # created_at comes from the database
        return account

    async def all(self) -> list[AdminAccount]:
        return list((await self.session.scalars(select(AdminAccount).order_by(AdminAccount.id))).all())
