"""Request/response schemas for the HTTP API (pydantic v2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------

class SlotIn(BaseModel):
    """One appended-sentence slot: default wording plus short rewrites."""

    name: str = Field(description="Slot name used in the template, e.g. {arrival_note}")
    default: str = Field(description="Original sentence (option 0)")
    alternatives: list[str] = Field(
        min_length=1,
        max_length=3,
        description="Short rewrite candidates; an empty string drops the sentence",
    )


class GroupIn(BaseModel):
    """One passenger group with its actual placeholder values."""

    id: str = Field(min_length=1, description="Dispatcher-assigned group id")
    values: dict[str, str] = Field(
        description="Actual values for {shift}, {meeting_point} and {departure_time}"
    )


class TrialCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "template": (
                        "Shuttle update: {shift} now departs at {departure_time} "
                        "from {meeting_point}. {arrival_note} {boarding_note}"
                    ),
                    "slots": [
                        {
                            "name": "arrival_note",
                            "default": "Please gather at the new meeting point 15 minutes before departure.",
                            "alternatives": ["Please gather 15 min early."],
                        },
                        {
                            "name": "boarding_note",
                            "default": "Show this message to the driver when boarding the shuttle.",
                            "alternatives": ["Show this to the driver."],
                        },
                    ],
                    "segment_limit": 2,
                    "groups": [
                        {
                            "id": "G1",
                            "values": {
                                "shift": "Bus A / CA123",
                                "meeting_point": "Terminal 2, Arrivals Door 4",
                                "departure_time": "08:40",
                            },
                        },
                        {
                            "id": "G2",
                            "values": {
                                "shift": "Bus B / MU510",
                                "meeting_point": "Terminal 1, Gate 7",
                                "departure_time": "09:05",
                            },
                        },
                    ],
                }
            ]
        }
    )

    template: str = Field(
        description=(
            "Message template with {shift}, {meeting_point}, {departure_time} "
            "placeholders plus one placeholder per declared slot"
        )
    )
    slots: list[SlotIn] = Field(
        default_factory=list,
        max_length=8,
        description="Appended-sentence slots (at most 8), each with one default and short rewrites",
    )
    segment_limit: Literal[1, 2] = Field(description="Unified segment cap shared by all groups")
    groups: list[GroupIn] = Field(min_length=1, description="Passenger groups with actual values")


class GroupsAppend(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "groups": [
                        {
                            "id": "G3",
                            "values": {
                                "shift": "Bus C / CA987",
                                "meeting_point": "Terminal 3, Door 12",
                                "departure_time": "10:20",
                            },
                        }
                    ]
                }
            ]
        }
    )

    groups: list[GroupIn] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------

class SlotView(BaseModel):
    name: str
    default: str
    alternatives: list[str]


class SlotChoice(BaseModel):
    option: int = Field(description="Chosen option index; 0 is the default sentence")
    text: str = Field(description="Chosen sentence text")
    is_default: bool


class GroupMessage(BaseModel):
    group_id: str
    message: str
    encoding: str = Field(description="gsm7 or ucs2")
    units: int = Field(description="Charged units: GSM-7 septets or UTF-16 code units")
    segments: int
    within_limit: bool


class TrialView(BaseModel):
    trial_id: str
    template: str
    segment_limit: int
    slots: list[SlotView]
    choices: dict[str, SlotChoice]
    rewrites: int = Field(description="Number of slots not using their default sentence")
    groups: list[GroupMessage]
    created_at: str


class AppendResult(BaseModel):
    trial_id: str
    added: list[GroupMessage]
    total_groups: int


class SendList(BaseModel):
    trial_id: str
    segment_limit: int
    messages: list[GroupMessage]
