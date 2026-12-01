"""Text search for clubs and events: PostgreSQL full-text ranking, with a fallback elsewhere."""

from __future__ import annotations

from typing import Any

from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db import connection
from django.db.models import Q, QuerySet
from rest_framework.exceptions import ValidationError

# The same configuration builds the vector and the query, so a match and its rank agree and do not
# depend on the database default. No extension or stored column is needed; the vector is built per
# query, which is fine at campus scale.
SEARCH_CONFIG = "english"
# The annotation that holds the rank. Its presence tells the caller the results are ranked.
SEARCH_RANK = "search_rank"


def text_search(
    queryset: QuerySet[Any], text: str, *, title_field: str, body_field: str
) -> QuerySet[Any]:
    """Keep the rows whose title or body match the text, ranked by relevance on PostgreSQL.

    On PostgreSQL a title match outweighs a body match, and an annotation named ``search_rank``
    holds the rank for the caller to order by. Any row whose title or body contains the text
    still matches, so a partial word such as "rob" finds "Robotics". Other databases do only the
    case-insensitive containment match, with no rank.

    Args:
        queryset: The rows to search. Must be a model queryset with both fields.
        text: What the student typed. Blank or whitespace means no search.
        title_field: The field searched with the higher weight.
        body_field: The field searched with the lower weight.

    Returns:
        The filtered queryset, unchanged when ``text`` is blank.

    Raises:
        ValidationError: If ``text`` contains a NUL character, which PostgreSQL cannot store in a
            query string.
    """
    if "\x00" in text:
        raise ValidationError({"q": "Search text cannot contain a NUL character."})
    term = text.strip()
    if not term:
        return queryset
    contains = Q(**{f"{title_field}__icontains": term}) | Q(**{f"{body_field}__icontains": term})
    if connection.vendor != "postgresql":
        return queryset.filter(contains)

    vector = SearchVector(title_field, weight="A", config=SEARCH_CONFIG) + SearchVector(
        body_field, weight="B", config=SEARCH_CONFIG
    )
    query = SearchQuery(term, config=SEARCH_CONFIG)
    return queryset.annotate(
        search_vector=vector, **{SEARCH_RANK: SearchRank(vector, query)}
    ).filter(Q(search_vector=query) | contains)
