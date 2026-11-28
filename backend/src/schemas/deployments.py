from pydantic import BaseModel, ConfigDict, Field


class DeployCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    device_id: str = Field(min_length=1, max_length=64)
    capacity_bytes: int = Field(ge=1, le=16_777_216)
    simulate_swap_failure: bool = False


class AssignCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    bristle_length_mm: float
    bundle_diameter_mm: float
    bristle_count: int
    material: str = Field(min_length=1, max_length=40)
    process_use: str = Field(min_length=1, max_length=40)
