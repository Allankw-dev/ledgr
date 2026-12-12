def name_key(name: str) -> str:
    """What makes two names the same to a person: "Grade 4", "grade 4" and "Grade4" are one grade."""
    return "".join(name.lower().split())
