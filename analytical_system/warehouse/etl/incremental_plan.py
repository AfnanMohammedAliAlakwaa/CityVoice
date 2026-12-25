"""Publication scope: never mark untouched warehouse rows as non-current."""
from collections import Counter
from .. import models as m
from .transform import require

DIMENSIONS={'categories':m.DimServiceCategory,'neighborhoods':m.DimLocation,'assets':m.DimAsset,'workers':m.DimFieldWorker,'teams':m.DimMaintenanceTeam}
FACTS=(m.FactComplaint,m.FactWorkOrder,m.FactAssetCondition)
TRACKED=tuple(DIMENSIONS.values())+FACTS

class PublicationPlan:
    def __init__(self,affected,full=False,event_ids=(),previous_run_id=None,checkpoint=None):
        self.affected=affected;self.full=full;self.event_ids=list(event_ids)
        self.previous_run_id=previous_run_id;self.checkpoint=checkpoint
        self.targets={};self.context={};self.reused=Counter();self.archived=Counter()
        self.before={};self.written={model.__name__:set() for model in TRACKED}

    def prepare(self,publisher):
        db=publisher.database
        self.before={model.__name__:model.objects.using(db).filter(is_current_source_record=True).count() for model in TRACKED}
        if self.full:
            for model in TRACKED:model.objects.using(db).filter(is_current_source_record=True).update(is_current_source_record=False)
            return
        for entity,model in DIMENSIONS.items():
            ids={r['id'] for r in publisher.data[entity]}
            existing={r.source_id:r for r in model.objects.using(db).filter(source_id__in=ids,is_current_source_record=True)}
            targets=set(self.affected.get(entity,())) | (ids-set(existing))
            self.targets[model.__name__]=targets;self.context[model.__name__]=existing
            model.objects.using(db).filter(source_id__in=targets,is_current_source_record=True).update(is_current_source_record=False)
        complaints=self.affected.get('complaints',set())
        m.FactComplaint.objects.using(db).filter(source_id__in=complaints,is_current_source_record=True).update(is_current_source_record=False)
        for model in (m.FactWorkOrder,m.FactAssetCondition):
            model.objects.using(db).filter(source_complaint_id__in=complaints,is_current_source_record=True).update(is_current_source_record=False)

    def reuse(self,model,source_id):
        if not self.full and model.__name__ in self.targets and source_id not in self.targets[model.__name__]:
            obj=self.context[model.__name__].get(source_id)
            if obj is not None:self.reused[model.__name__]+=1;return obj
        return None

    def record_write(self,model,source_id):self.written[model.__name__].add(source_id)

    def reconcile(self,publisher):
        db=publisher.database;scope=self.affected.get('complaints',set())
        for model in TRACKED:
            query=model.objects.using(db).filter(is_current_source_record=True)
            if not self.full:
                if model==m.FactComplaint:query=query.filter(source_id__in=scope)
                elif model in (m.FactWorkOrder,m.FactAssetCondition):query=query.filter(source_complaint_id__in=scope)
                else:query=query.filter(source_id__in=self.targets[model.__name__])
            require(query.count()==publisher.loaded[model.__name__],'RECONCILIATION_FAILED:'+model.__name__)
        self.after={model.__name__:model.objects.using(db).filter(is_current_source_record=True).count() for model in TRACKED}

    def metadata(self):
        return {'mode':'full_snapshot_upsert' if self.full else 'incremental_cdc',
            'tracking_contract':'cityvoice-cdc-1','source_event_count':len(self.event_ids),
            'previous_successful_run':self.previous_run_id,
            'affected_source_ids':{e:len(ids) for e,ids in self.affected.items() if ids},
            'reference_context_reused':dict(self.reused),
            'warehouse_current_counts':self.after,
            'warehouse_current_counts_before':self.before,
            'semantics':'Full baseline once; then committed unacknowledged changes plus affected dependency closure. Source acknowledgement follows destination commit.'}
