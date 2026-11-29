ALTER TABLE "Sale"
ADD COLUMN "discountReason" TEXT;

ALTER TABLE "SaleItem"
ADD COLUMN "listUnitPrice" DECIMAL(14, 2),
ADD COLUMN "priceOverrideReason" TEXT;
