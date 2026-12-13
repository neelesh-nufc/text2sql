FIELD_ALIASES = {
    "country": {"invoice.billing_country", "customer.country"},
}

TEXT_TYPES = {"text", "character varying", "character"}


def normalize(label):
    return " ".join(label.casefold().replace("_", " ").replace(".", " ").split())


def find_field_candidates(field_label, catalog, *, text_only=True):
    label = normalize(field_label)
    aliases = FIELD_ALIASES.get(label)
    candidates = {}

    for row in catalog["columns"]:
        if text_only and row["data_type"] not in TEXT_TYPES:
            continue

        table = row["table_name"]
        column = row["column_name"]
        field_id = f"{table}.{column}"

        if aliases is not None:
            matches = field_id in aliases
        else:
            matches = label in {normalize(column), normalize(field_id)}

        if matches:
            candidates[field_id] = normalize(field_id).capitalize()

    return candidates