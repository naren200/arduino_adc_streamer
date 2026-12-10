"""Per-route display leakage overrides; electrical inputs and recordings stay immutable."""
import copy
import math
from dataclasses import replace


def selection_key(source,gid):
    from .force_evidence import digest
    group=source.data['mapping']['groups'][gid];provenance=source.data['provenance']
    return digest(dict(board_instance=provenance['board_instance'],origin=provenance['origin'],
        group_id=gid,connector=group['array'],array_label=source.data['array_labels'][str(group['array'])]))


def with_fitted_defaults(parameters, entries):
    from .v2_rl_fit import validated_default
    result=copy.deepcopy(parameters)
    if result.method!='V2':return result
    for ref,model in result.models.items():
        key='%d:%d'%ref;entry=entries.get(key,{});fit=validated_default(entry,model.params)
        if fit:
            value=fit['r_l_ohm']
            result.models[ref]=replace(model,params=replace(model.params,r_l_ohm=value))
            label=fit['r_l_origin']+(' (short lag; longer lags flagged)' if fit['selection']=='short_lag' else '')
            result.r_l[key]=dict(r_l_ohm=value,fit_r_l_ohm=value,source=label,fit_source=label,se_ohm=fit.get('se_ohm'),fit_se_ohm=fit.get('se_ohm'),flags=fit.get('flags',[]))
        elif entry.get('r_l_fit'):
            assumed=entry.get('r_l_assumed_ohm',model.params.r_l_ohm)
            result.models[ref]=replace(model,params=replace(model.params,r_l_ohm=assumed))
            result.notes.append(result.positions[ref]+': latest R_l fit not applicable; using the electrical fit assumption')
    return result


def apply(parameters, values=None):
    result = copy.deepcopy(parameters)
    if result.method != 'V2':return result
    values = values or {}
    rows = {}
    changed = False
    for ref, model in result.models.items():
        key = '%d:%d' % ref
        prior = result.r_l.get(key, {})
        fitted = prior.get('fit_r_l_ohm', model.params.r_l_ohm)
        value = float(values.get(key, prior.get('r_l_ohm', model.params.r_l_ohm)))
        if not math.isfinite(value) or value <= 0:raise ValueError('R_l must be finite and positive for '+key)
        changed |= value != model.params.r_l_ohm
        result.models[ref] = replace(model, params=replace(model.params, r_l_ohm=value))
        source = prior.get('fit_source', 'assumed in V2 fit')
        rows[key] = dict(r_l_ohm=value, fit_r_l_ohm=fitted,
            source=source if value == fitted else 'display override', fit_source=source,
            se_ohm=prior.get('fit_se_ohm',prior.get('se_ohm')) if value==fitted else None,
            fit_se_ohm=prior.get('fit_se_ohm',prior.get('se_ohm')),flags=prior.get('flags',[]))
    result.r_l = rows
    if changed:
        result.drift = None;result.correction_status = 'none'
        result.notes.append('R_l changed; previous drift correction is not reused')
    return result
