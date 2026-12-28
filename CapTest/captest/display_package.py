"""Display-only partial electrical eligibility; calibration still requires a complete package."""
from . import force_model as fm, force_export as fx
from .array_labels import check_entry


def models_and_reasons(inputs, gid):
    group=inputs.data['mapping']['groups'].get(gid)
    if group is None:raise ValueError('Select an Array and PZT')
    label=inputs.data['array_labels'][str(group['array'])]
    if label is None:raise ValueError('Connector is not connected')
    models={};reasons={};v2=getattr(inputs,'method','V1')=='V2'
    rows={tuple(r['ref']):r for r in (inputs.latest(gid) or {}).get('routes',[])}
    for route in group['routes']:
        ref=(route['adc'],route['input']);name='%d:%d'%ref
        try:
            if v2:
                if ref not in inputs._models:raise ValueError(inputs._reasons.get(name,'no usable V2 fit'))
                check_entry(inputs._entries[name],inputs.data['array_labels'],group['array'])
                models[ref]=inputs._models[ref]
            else:
                row=rows.get(ref)
                if row is None:raise ValueError('no V1 fit')
                problems=fx.route_quality(row)
                if problems:raise ValueError('; '.join(problems))
                check_entry(row,inputs.data['array_labels'],group['array'])
                models[ref]=fm.RouteModel(ref,row['r_bias_ohm'],row['c_total_f'],row['v_d_v'],row['c0'],
                    row['c1_per_v'],row['qv_v'],row['d_min_v'] if row['d_min_v'] is not None else float('nan'),
                    row['d_max_v'] if row['d_max_v'] is not None else float('nan'),inputs.data['acquisition']['signature'])
        except (ValueError,KeyError,TypeError) as exc:reasons[name]=str(exc)
    if not models:raise ValueError('Electrical inputs not usable: '+'; '.join(reasons.values()))
    return models,reasons
