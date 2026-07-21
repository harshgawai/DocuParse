from sqlalchemy import Column, Integer, String, Float, DateTime
from datetime import datetime
from backend.database import Base

class InvoiceRecord(Base):
    __tablename__ = "invoices"
    
    id = Column(Integer, primary_key=True, index=True)
    filename = Column(String, index=True)
    vendor_name = Column(String, nullable=True)
    total_amount = Column(Float, nullable=True)
    date_issued = Column(String, nullable=True)
    processed_at = Column(DateTime, default=datetime.utcnow)
