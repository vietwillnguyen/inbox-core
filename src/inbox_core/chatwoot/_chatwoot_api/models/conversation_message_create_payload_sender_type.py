from typing import Literal

ConversationMessageCreatePayloadSenderType = Literal["AgentBot"]

CONVERSATION_MESSAGE_CREATE_PAYLOAD_SENDER_TYPE_VALUES: set[
    ConversationMessageCreatePayloadSenderType
] = {
    "AgentBot",
}


def check_conversation_message_create_payload_sender_type(
    value: str,
) -> ConversationMessageCreatePayloadSenderType:
    if value in CONVERSATION_MESSAGE_CREATE_PAYLOAD_SENDER_TYPE_VALUES:
        return value
    raise TypeError(
        f"Unexpected value {value!r}. Expected one of {CONVERSATION_MESSAGE_CREATE_PAYLOAD_SENDER_TYPE_VALUES!r}"
    )
