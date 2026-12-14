import os
from datetime import datetime
from dotenv import load_dotenv
from sqlalchemy import create_engine, text, ForeignKey, Numeric, Unicode, String, func
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

load_dotenv()
DB_NAME = os.getenv("DB_NAME", "farm_market")

def url(database):
    return URL.create("mssql+pyodbc", host=os.getenv("DB_SERVER", "localhost"), database=database,
        query={"driver": "ODBC Driver 18 for SQL Server", "Trusted_Connection": "yes",
               "TrustServerCertificate": "yes"})

def create_database():
    master = create_engine(url("master"), isolation_level="AUTOCOMMIT")
    with master.connect() as c:
        c.execute(text(f"IF DB_ID('{DB_NAME}') IS NULL CREATE DATABASE [{DB_NAME}]"))

engine = create_engine(url(DB_NAME), pool_pre_ping=True)
Session = sessionmaker(engine)

def migrate_legacy_schema():
    with engine.begin() as connection:
        connection.execute(text("""
            IF OBJECT_ID(N'dbo.Users', N'U') IS NOT NULL
            BEGIN
                IF COL_LENGTH(N'dbo.Users', N'password_hash') IS NULL
                   AND COL_LENGTH(N'dbo.Users', N'PasswordHash') IS NOT NULL
                    EXEC sp_rename N'dbo.Users.PasswordHash', N'password_hash', N'COLUMN';

                IF COL_LENGTH(N'dbo.Users', N'district') IS NULL
                    ALTER TABLE dbo.Users ADD district NVARCHAR(60) NOT NULL
                        CONSTRAINT DF_Users_district DEFAULT N'-';

                IF COL_LENGTH(N'dbo.Users', N'active') IS NULL
                    ALTER TABLE dbo.Users ADD active BIT NOT NULL
                        CONSTRAINT DF_Users_active DEFAULT 1;
            END
        """))

class Base(DeclarativeBase): pass

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Unicode(100))
    mobile: Mapped[str] = mapped_column(String(15), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(10))
    district: Mapped[str] = mapped_column(Unicode(60))
    active: Mapped[bool] = mapped_column(default=True)

class Crop(Base):
    __tablename__ = "crops"
    id: Mapped[int] = mapped_column(primary_key=True)
    farmer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(Unicode(60), index=True)
    quantity: Mapped[float] = mapped_column(Numeric(12, 2, asdecimal=False))
    price: Mapped[float] = mapped_column(Numeric(12, 2, asdecimal=False))
    farmer: Mapped[User] = relationship()

class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    crop_id: Mapped[int] = mapped_column(ForeignKey("crops.id"))
    dealer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    quantity: Mapped[float] = mapped_column(Numeric(12, 2, asdecimal=False))
    price: Mapped[float] = mapped_column(Numeric(12, 2, asdecimal=False))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    crop: Mapped[Crop] = relationship()
    dealer: Mapped[User] = relationship()

class Price(Base):
    __tablename__ = "prices"
    id: Mapped[int] = mapped_column(primary_key=True)
    retailer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    crop: Mapped[str] = mapped_column(Unicode(60))
    market: Mapped[str] = mapped_column(Unicode(60))
    price: Mapped[float] = mapped_column(Numeric(12, 2, asdecimal=False))
    created: Mapped[datetime] = mapped_column(server_default=func.now())
    retailer: Mapped[User] = relationship()
