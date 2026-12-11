from typing import Any

import requests

from recipesauto.context import Context
from recipesauto.utils import check_zim_name

context = Context.get()

GRAPHQL_URL = "https://gql.ted.com/graphql"

# GraphQL operation listing the topics of https://www.ted.com/talks, along with
# their number of talks, as the facets of an unfiltered talks search. Only topics
# which have at least one talk are listed.
TOPICS_QUERY_NAME = "TalkIndexTopics"
TOPICS_QUERY = """\
query TalkIndexTopics {
  search(
    q: ""
    category: VIDEOS
    talkFilters: {}
    talkSort: NEWEST
    page: 1
    perPage: 1
  ) {
    status
    talkFacets {
      topics {
        value
        count
      }
    }
  }
}
"""

MINIMUM_VIDEOS_NUMBER = 5


def get_recipe_tag() -> str:
    return "ted-by-topic"


TED_TAGS = {"gaming": "gaming", "conducting": "Music"}


def get_expected_recipes() -> list[dict[str, Any]]:
    topics = [
        topic["value"]
        for topic in _get_ted_topics()
        if topic["count"] >= MINIMUM_VIDEOS_NUMBER  # do not consider too small topics
    ]
    return [
        {
            "category": "ted",
            "config": {
                "offliner": {
                    "description": f"A collection of TED videos about {topic}",
                    "title": f"TED {topic}",
                    "topics": topic,
                    "name": check_zim_name(f"ted_mul_{_get_clean_topic_name(topic)}"),
                    "format": "webm",
                    "low-quality": True,
                    "optimization-cache": context.values["ted_optim_url"],
                    "output": "/output",
                    "tmp-dir": "/output",
                    "subtitles": "all",
                    "publisher": "openZIM",
                    "offliner_id": "ted",
                    "tags": TED_TAGS.get(topic),
                },
                "image": {
                    "name": "ghcr.io/openzim/ted",
                    "tag": "3.3.0",
                },
                "monitor": False,
                "platform": "ted",
                "resources": {
                    "cpu": 3,
                    "disk": 32212254720,
                    "memory": _get_memory_for_topic(topic),
                },
                "warehouse_path": "/ted",
            },
            "enabled": True,
            "language": "mul",
            "name": f"ted_topic_{_get_clean_topic_name(topic)}",
            "periodicity": "quarterly",
            "tags": [
                "ted-by-topic",
            ],
            "version": "3.3.0",
            "archived": False,
            "context": "",
            "offliner": "ted",
        }
        for topic in topics
    ] + [
        {
            "category": "ted",
            "config": {
                "offliner": {
                    "description": "A collection of all TED videos",
                    "title": "All TED videos",
                    "topics": "all",
                    "name": check_zim_name("ted_mul_all"),
                    "format": "webm",
                    "low-quality": True,
                    "optimization-cache": context.values["ted_optim_url"],
                    "output": "/output",
                    "tmp-dir": "/output",
                    "subtitles": "all",
                    "publisher": "openZIM",
                    "offliner_id": "ted",
                },
                "image": {
                    "name": "ghcr.io/openzim/ted",
                    "tag": "3.3.0",
                },
                "monitor": False,
                "platform": "ted",
                "resources": {
                    "cpu": 3,
                    "disk": 214748364800,
                    "memory": 8589934592,
                },
                "warehouse_path": "/ted",
            },
            "enabled": True,
            "language": "mul",
            "name": "ted_topic_all",
            "periodicity": "quarterly",
            "tags": [
                "ted-by-topic",
            ],
            "version": "3.3.0",
            "archived": False,
            "context": "",
            "offliner": "ted",
        }
    ]


def _get_ted_topics() -> list[dict[str, Any]]:
    """topics of ted.com/talks, each with its number of talks"""

    req = requests.post(
        GRAPHQL_URL,
        headers={"User-Agent": "Mozilla/5.0"},
        json={"operationName": TOPICS_QUERY_NAME, "query": TOPICS_QUERY},
        timeout=context.http_timeout,
    )
    req.raise_for_status()
    result = req.json()
    if errors := result.get("errors"):
        raise ValueError(f"TED topics list returned error(s): {errors}")
    topics = result["data"]["search"]["talkFacets"]["topics"]
    if not topics:
        raise ValueError("TED topics list came back empty")
    return topics


def _get_memory_for_topic(topic: str) -> int:
    clean_topic = _get_clean_topic_name(topic)
    if clean_topic == "ted-conference":
        return 4294967296
    if clean_topic == "animation":
        return 3221225472
    return 2147483648


def _get_clean_topic_name(ted_topic_name: str) -> str:
    clean_topic = ted_topic_name.strip().replace(" ", "-").replace("'", "")
    if "lgbtqia+" in clean_topic:
        clean_topic = clean_topic.replace("lgbtqia+", "lgbtqia")
    if "español" in clean_topic:
        clean_topic = clean_topic.replace("español", "espanol")
    return clean_topic
