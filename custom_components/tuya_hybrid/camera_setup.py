"""Camera discovery/provisioning intent model. No real camera/network actions.

A user's explicit setup request can enable advertised ONVIF and then probe
known local endpoints. Credential changes remain a separate explicit decision.
"""
from dataclasses import dataclass
from enum import StrEnum


class VideoMode(StrEnum):
    LOCAL_ONLY = "local_only"
    LOCAL_FIRST = "local_first"
    CLOUD_ONLY = "cloud_only"


class SetupNext(StrEnum):
    READ_CAPABILITIES = "read_capabilities"
    ASK_ENABLE_ONVIF = "ask_enable_onvif"
    ENABLE_ONVIF = "enable_onvif"
    VERIFY_ONVIF_ENABLED = "verify_onvif_enabled"
    DISCOVER_ONVIF_PROFILES = "discover_onvif_profiles"
    ASK_CAMERA_CREDENTIALS = "ask_camera_credentials"
    VALIDATE_LOCAL_STREAM = "validate_local_stream"
    READY_LOCAL = "ready_local"
    ASK_CLOUD_VIDEO = "ask_cloud_video"
    READY_CLOUD = "ready_cloud"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class CameraEvidence:
    onvif_advertised: bool = False
    onvif_enabled: bool | None = None
    local_route_verified: bool | None = None
    enable_requested: bool = False
    enable_declined: bool = False
    enable_sent: bool = False
    profiles_found: bool | None = None
    authentication_required: bool = False
    credentials_supplied: bool = False
    local_stream_verified: bool | None = None
    cloud_stream_advertised: bool = False
    cloud_video_approved: bool = False


def next_step(e: CameraEvidence, mode: VideoMode) -> SetupNext:
    if mode != VideoMode.CLOUD_ONLY:
        if e.local_stream_verified is True:
            return SetupNext.READY_LOCAL
        if e.local_route_verified is None and e.onvif_advertised:
            return SetupNext.READ_CAPABILITIES
        if e.onvif_advertised and e.local_route_verified and not e.enable_declined:
            if e.onvif_enabled is not True:
                if e.enable_sent:
                    return SetupNext.VERIFY_ONVIF_ENABLED
                if e.onvif_enabled is None:
                    return SetupNext.READ_CAPABILITIES
                if not e.enable_requested:
                    return SetupNext.ASK_ENABLE_ONVIF
                return SetupNext.ENABLE_ONVIF
            if e.authentication_required and not e.credentials_supplied:
                return SetupNext.ASK_CAMERA_CREDENTIALS
            if e.profiles_found is None:
                return SetupNext.DISCOVER_ONVIF_PROFILES
            if e.profiles_found and e.local_stream_verified is None:
                return SetupNext.VALIDATE_LOCAL_STREAM
        if mode == VideoMode.LOCAL_ONLY:
            return SetupNext.UNAVAILABLE
    if e.cloud_stream_advertised:
        if not e.cloud_video_approved:
            return SetupNext.ASK_CLOUD_VIDEO
        return SetupNext.READY_CLOUD
    return SetupNext.UNAVAILABLE
