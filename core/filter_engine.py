# -*- coding: utf-8 -*-
"""Streaming, cancellable numeric filtering; blank bounds mean unbounded."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Iterable, Mapping, Any, Callable

@dataclass(frozen=True)
class NumericRange:
    minimum: float|None=None
    maximum: float|None=None
    def matches(self,value):
        if value in (None,''): return True  # missing data is not a reason to delete
        try: n=float(str(value).replace(',','').replace('$','').strip())
        except (TypeError,ValueError): return True
        return (self.minimum is None or n>=self.minimum) and (self.maximum is None or n<=self.maximum)

@dataclass
class FilterSpec:
    age: NumericRange=NumericRange()
    property_value: NumericRange=NumericRange()
    total_assets: NumericRange=NumericRange()
    stocks: NumericRange=NumericRange()
    cash: NumericRange=NumericRange()
    custom: dict[str,NumericRange]|None=None

class FilterEngine:
    def __init__(self,batch_size=500): self.batch_size=max(100,min(int(batch_size),2000))
    def iter_filtered_batches(self,records: Iterable[Mapping[str,Any]],spec: FilterSpec,cancel=None,progress:Callable[[int],None]|None=None):
        """Yield bounded result batches so GUI tables can render incrementally."""
        batch=[]; count=0
        mapping={'age':spec.age,'property_value':spec.property_value,'total_assets':spec.total_assets,'stocks':spec.stocks,'cash':spec.cash}
        mapping.update(spec.custom or {})
        for rec in records:
            if cancel is not None and cancel.is_set(): raise InterruptedError('筛选已取消')
            ok=True
            for field,rng in mapping.items():
                if field in rec and not rng.matches(rec.get(field)): ok=False; break
            if ok: batch.append(rec)
            count+=1
            if len(batch)>=self.batch_size:
                yield batch; batch=[]
            if progress and count%self.batch_size==0: progress(count)
        if batch: yield batch
        if progress: progress(count)

    def run(self,records: Iterable[Mapping[str,Any]],spec: FilterSpec,cancel=None,progress:Callable[[int],None]|None=None):
        """Convenience API. For large datasets consume iter_filtered_batches instead."""
        return [row for batch in self.iter_filtered_batches(records,spec,cancel,progress) for row in batch]
