import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal
import bcrypt, jwt
from fastapi import FastAPI, Depends, HTTPException
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from db import Base, Session, engine, create_database, migrate_legacy_schema, User, Crop, Offer, Price

SECRET = os.environ["JWT_SECRET"]
hash_pw = lambda p: bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()

@asynccontextmanager
async def lifespan(_):
    create_database()
    migrate_legacy_schema()
    Base.metadata.create_all(engine)
    mobile, pw = os.getenv("ADMIN_MOBILE"), os.getenv("ADMIN_PASSWORD")
    with Session.begin() as s:
        if mobile and pw and not s.scalar(select(User).where(User.mobile == mobile)):
            s.add(User(name="Admin", mobile=mobile, password_hash=hash_pw(pw), role="admin", district="-"))
    yield

app = FastAPI(title="Farm Market API", lifespan=lifespan)

def db():
    with Session() as s:
        yield s

def role(*allowed):
    def check(cred=Depends(HTTPBearer()), s=Depends(db)):
        try:
            uid = int(jwt.decode(cred.credentials, SECRET, algorithms=["HS256"])["sub"])
        except jwt.PyJWTError:
            raise HTTPException(401, "Please sign in again")
        user = s.get(User, uid)
        if not user or not user.active:
            raise HTTPException(401, "Account is not active")
        if allowed and user.role not in allowed:
            raise HTTPException(403, "Not allowed for your role")
        return user
    return check

class Login(BaseModel):
    mobile: str = Field(pattern=r"^\d{10}$")
    password: str = Field(min_length=8, max_length=64)

class Register(Login):
    name: str = Field(min_length=2, max_length=100)
    district: str = Field(min_length=2, max_length=60)
    role: Literal["farmer", "dealer", "retailer"]

class Amount(BaseModel):
    quantity: float = Field(gt=0, le=1_000_000)
    price: float = Field(gt=0, le=10_000_000)

class CropIn(Amount):
    name: str = Field(min_length=2, max_length=60)

class PriceIn(BaseModel):
    crop: str = Field(min_length=2, max_length=60)
    market: str = Field(min_length=2, max_length=60)
    price: float = Field(gt=0, le=10_000_000)

def session_for(u):
    token = jwt.encode({"sub": str(u.id), "exp": datetime.now(timezone.utc) + timedelta(hours=12)}, SECRET, "HS256")
    return {"token": token, "name": u.name, "role": u.role}

@app.post("/api/register")
def register(body: Register, s=Depends(db)):
    if s.scalar(select(User).where(User.mobile == body.mobile)):
        raise HTTPException(409, "Mobile number already registered")
    user = User(**body.model_dump(exclude={"password"}), password_hash=hash_pw(body.password))
    s.add(user); s.commit()
    return session_for(user)

@app.post("/api/login")
def login(body: Login, s=Depends(db)):
    u = s.scalar(select(User).where(User.mobile == body.mobile))
    if not u or not u.active or not bcrypt.checkpw(body.password.encode(), u.password_hash.encode()):
        raise HTTPException(401, "Wrong mobile number or password")
    return session_for(u)

def crop_out(c):
    return {"id": c.id, "name": c.name, "quantity": c.quantity, "price": c.price,
            "farmer": c.farmer.name, "district": c.farmer.district}

@app.post("/api/crops")
def add_crop(body: CropIn, u=Depends(role("farmer")), s=Depends(db)):
    s.add(Crop(farmer_id=u.id, **body.model_dump())); s.commit()
    return {"ok": True}

@app.get("/api/crops")
def crops(name: str = "", district: str = "", min_qty: float = 0, u=Depends(role()), s=Depends(db)):
    q = select(Crop).join(Crop.farmer).where(User.active, Crop.quantity > 0, Crop.quantity >= min_qty)
    if u.role == "farmer": q = q.where(Crop.farmer_id == u.id)
    if name: q = q.where(Crop.name.contains(name, autoescape=True))
    if district: q = q.where(User.district.contains(district, autoescape=True))
    return [crop_out(c) for c in s.scalars(q.order_by(Crop.id.desc()).limit(100))]

@app.post("/api/crops/{crop_id}/offers")
def make_offer(crop_id: int, body: Amount, u=Depends(role("dealer")), s=Depends(db)):
    crop = s.get(Crop, crop_id)
    if not crop or body.quantity > crop.quantity:
        raise HTTPException(400, "Quantity not available")
    s.add(Offer(crop_id=crop_id, dealer_id=u.id, **body.model_dump())); s.commit()
    return {"ok": True}

@app.get("/api/offers")
def offers(u=Depends(role("farmer", "dealer")), s=Depends(db)):
    q = select(Offer).join(Offer.crop)
    q = q.where(Crop.farmer_id == u.id if u.role == "farmer" else Offer.dealer_id == u.id)
    return [{"id": o.id, "crop": o.crop.name, "farmer": o.crop.farmer.name, "dealer": o.dealer.name,
             "quantity": o.quantity, "price": o.price, "status": o.status}
            for o in s.scalars(q.order_by(Offer.id.desc()).limit(100))]

@app.post("/api/offers/{offer_id}/{action}")
def respond(offer_id: int, action: Literal["accept", "decline"], u=Depends(role("farmer")), s=Depends(db)):
    offer = s.get(Offer, offer_id)
    if not offer or offer.crop.farmer_id != u.id:
        raise HTTPException(404, "Offer not found")
    # Lock the crop row so two offers cannot sell the same stock
    crop = s.scalar(select(Crop).where(Crop.id == offer.crop_id)
                    .with_hint(Crop, "WITH (UPDLOCK, ROWLOCK)", "mssql")
                    .execution_options(populate_existing=True))
    s.refresh(offer)
    if offer.status != "pending":
        raise HTTPException(409, "Offer already answered")
    if action == "accept":
        if offer.quantity > crop.quantity:
            raise HTTPException(409, "Not enough quantity left")
        crop.quantity -= offer.quantity
    offer.status = "accepted" if action == "accept" else "declined"
    s.commit()
    return {"ok": True}

@app.get("/api/prices")
def prices(u=Depends(role()), s=Depends(db)):
    return [{"id": p.id, "crop": p.crop, "market": p.market, "price": p.price,
             "retailer": p.retailer.name, "date": p.created.date()}
            for p in s.scalars(select(Price).order_by(Price.id.desc()).limit(100))]

@app.post("/api/prices")
def publish(body: PriceIn, u=Depends(role("retailer")), s=Depends(db)):
    s.add(Price(retailer_id=u.id, **body.model_dump())); s.commit()
    return {"ok": True}

@app.get("/api/admin")
def dashboard(u=Depends(role("admin")), s=Depends(db)):
    count = lambda m, *w: s.scalar(select(func.count()).select_from(m).where(*w))
    return {
        "stats": {"Farmers": count(User, User.role == "farmer"), "Dealers": count(User, User.role == "dealer"),
                  "Listings": count(Crop, Crop.quantity > 0), "Pending offers": count(Offer, Offer.status == "pending")},
        "users": [{"id": x.id, "name": x.name, "mobile": x.mobile, "role": x.role,
                   "district": x.district, "active": x.active}
                  for x in s.scalars(select(User).where(User.role != "admin").order_by(User.id.desc()))]}

@app.post("/api/admin/users/{user_id}/toggle")
def toggle(user_id: int, u=Depends(role("admin")), s=Depends(db)):
    x = s.get(User, user_id)
    if not x or x.role == "admin":
        raise HTTPException(404, "User not found")
    x.active = not x.active; s.commit()
    return {"ok": True}
