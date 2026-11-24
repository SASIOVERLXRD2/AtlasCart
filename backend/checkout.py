from pydantic import BaseModel, Field, StrictInt


class CartItemIn(BaseModel):
    product_id: StrictInt = Field(gt=0)
    quantity: StrictInt = Field(ge=1, le=20)
