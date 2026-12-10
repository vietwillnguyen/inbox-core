from typing import Literal

ConversationListSortBy = Literal[
    "created_at_asc",
    "created_at_desc",
    "last_activity_at_asc",
    "last_activity_at_desc",
    "last_message_at_asc",
    "last_message_at_desc",
    "priority_asc",
    "priority_desc",
    "priority_desc_created_at_asc",
    "unread",
    "waiting_since_asc",
    "waiting_since_desc",
]

CONVERSATION_LIST_SORT_BY_VALUES: set[ConversationListSortBy] = {
    "created_at_asc",
    "created_at_desc",
    "last_activity_at_asc",
    "last_activity_at_desc",
    "last_message_at_asc",
    "last_message_at_desc",
    "priority_asc",
    "priority_desc",
    "priority_desc_created_at_asc",
    "unread",
    "waiting_since_asc",
    "waiting_since_desc",
}


def check_conversation_list_sort_by(value: str) -> ConversationListSortBy:
    if value in CONVERSATION_LIST_SORT_BY_VALUES:
        return value
    raise TypeError(
        f"Unexpected value {value!r}. Expected one of {CONVERSATION_LIST_SORT_BY_VALUES!r}"
    )
