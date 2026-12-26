# -*- coding: utf-8 -*-
from pipeline.core.flow.io import SimpleItemSchema


class OutputIdSchema(SimpleItemSchema):
    """组件保留原有标量类型，序列化时说明上游也可能返回另一种 ID 类型。"""

    def __init__(self, description, legacy_type="string"):
        self.legacy_type = legacy_type
        super().__init__(description=description)

    def _type(self):
        return self.legacy_type

    def as_dict(self):
        schema = super().as_dict()
        schema["type"] = ["integer", "string"]
        return schema
