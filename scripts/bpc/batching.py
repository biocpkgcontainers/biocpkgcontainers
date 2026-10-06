"""Grouping of stale items into build batches."""


def pack(items, max_weight, max_items):
    """First-fit-decreasing by item weight, separately for each priority.

    Items are dicts with "key", "weight" and "priority" (lowest first). Batches
    never mix priorities and are returned most urgent first, so that a job cap
    defers the least urgent items. An item heavier than max_weight gets a batch
    of its own.
    """
    if max_weight < 1 or max_items < 1:
        raise ValueError("max_weight and max_items must be positive")
    batches = []
    for priority in sorted({i["priority"] for i in items}):
        batches += _ffd([i for i in items if i["priority"] == priority], max_weight, max_items)
    return batches


def prioritise(batches):
    """Stable order across targets, most urgent batches first."""
    return sorted(batches, key=lambda b: min(i["priority"] for i in b["items"]))


def cap(batches, max_jobs):
    """Split batches into those that run now and those deferred to a later run."""
    if max_jobs < 0:
        raise ValueError("max_jobs must not be negative")
    return batches[:max_jobs], batches[max_jobs:]


def _ffd(items, max_weight, max_items):
    bins = []
    for item in sorted(items, key=lambda i: (-i["weight"], i["key"])):
        for b in bins:
            if len(b["items"]) < max_items and b["weight"] + item["weight"] <= max_weight:
                b["items"].append(item)
                b["weight"] += item["weight"]
                break
        else:
            bins.append({"items": [item], "weight": item["weight"]})
    return [b["items"] for b in bins]
