"""Validate requested measurement settings using the hub contract."""
from decimal import Decimal
from pydantic import BaseModel,ConfigDict,Field,field_validator,model_validator

class MeasurementConfig(BaseModel):
    model_config=ConfigDict(extra='forbid')
    interval_s:int=Field(strict=True,ge=1,le=65535)
    temp_high_c:float=Field(strict=True,ge=-55,le=125,allow_inf_nan=False)
    temp_low_c:float=Field(strict=True,ge=-55,le=125,allow_inf_nan=False)

    @field_validator('temp_high_c','temp_low_c')
    @classmethod
    def precision(cls,value):
        if Decimal(str(value)).normalize().as_tuple().exponent < -2:
            raise ValueError('온도는 소수 둘째 자리까지 입력해주세요.')
        return value

    @model_validator(mode='after')
    def limits(self):
        if self.temp_low_c>=self.temp_high_c:
            raise ValueError('최저 온도는 최고 온도보다 낮아야 합니다.')
        return self

def requested_config(row):
    return MeasurementConfig(interval_s=row['interval_s'] if row['interval_s'] is not None else 600,
        temp_high_c=row['max_temp'],temp_low_c=row['min_temp']).model_dump()
