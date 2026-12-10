"""Frozen correction decoding and signed charge conversion."""


from ..identity import reject_obsolete_tree


def bias_values(record):
    if record:
        reject_obsolete_tree(record)
    if record and record.get("correction_kind") == "charge_rate":
        return {tuple(map(int, key.split(":"))): 0.0 for key in record["routes"]}
    return (
        {
            tuple(map(int, key.split(":"))): row["bias_v"]
            for key, row in record["routes"].items()
        }
        if record
        else None
    )


def drift_values(record):
    if record:
        reject_obsolete_tree(record)
    return (
        {
            tuple(map(int, key.split(":"))): row["q_rate_c_per_s"]
            for key, row in record["routes"].items()
        }
        if record and record.get("correction_kind") == "charge_rate"
        else None
    )


def charge_increment(
    capacitance_f, residual_v, polarity, *, rate_c_per_s=0.0, dt_s=0.0
):
    return polarity * capacitance_f * residual_v - rate_c_per_s * dt_s
