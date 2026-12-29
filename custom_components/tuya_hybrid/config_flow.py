"""Config flow for Tuya."""

from collections.abc import Mapping
from typing import Any, override

import probatio
from tuya_sharing import LoginControl

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.helpers import selector

from .local_runtime import CONF_NATIVE_ENTRY, CONF_INCLUDE_CLOUD_ONLY, CONF_CLOUD_FALLBACK, CONF_CLOUD_VIDEO, CONF_DEVICE_OPTIONS, CONF_LOCAL_HOST, CONF_PROTOCOL, CONF_MODE, CONF_RESERVE_LOCAL, Target, ALLOWED_PROTOCOLS
from .offline_catalogue import CONF_OFFLINE_STARTUP
from .const import (
    CONF_ENDPOINT,
    CONF_TERMINAL_ID,
    CONF_TOKEN_INFO,
    CONF_USER_CODE,
    DOMAIN,
    TUYA_CLIENT_ID,
    TUYA_RESPONSE_CODE,
    TUYA_RESPONSE_MSG,
    TUYA_RESPONSE_QR_CODE,
    TUYA_RESPONSE_RESULT,
    TUYA_RESPONSE_SUCCESS,
    TUYA_SCHEMA,
)


class TuyaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Tuya config flow."""

    __user_code: str
    __qr_code: str

    def __init__(self) -> None:
        """Initialize the config flow."""
        self.__login_control = LoginControl()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a loaded official account, or use the standalone QR flow."""
        if user_input is None and self.hass.config_entries.async_entries("tuya"):
            return self.async_show_menu(step_id="user",menu_options=["existing_account","new_account"])
        return await self.async_step_new_account(user_input, legacy=True)

    async def async_step_existing_account(self,user_input=None):
        accounts=[e for e in self.hass.config_entries.async_entries("tuya") if e.state.value=="loaded"]
        errors={}
        if user_input is not None:
            selected=user_input[CONF_NATIVE_ENTRY]
            account=next((e for e in accounts if e.entry_id==selected),None)
            if account:
                await self.async_set_unique_id("native:"+selected)
                self._abort_if_unique_id_configured()
                from .account_ownership import CONF_TAKEOVER_ON_SETUP
                data={CONF_NATIVE_ENTRY:selected}
                if user_input.get(CONF_TAKEOVER_ON_SETUP):data[CONF_TAKEOVER_ON_SETUP]=True
                return self.async_create_entry(title="Tuya Hybrid ("+account.title+")",data=data)
            errors["base"]="native_unavailable"
        return self.async_show_form(step_id="existing_account",errors=errors,data_schema=probatio.Schema({
            probatio.Required(CONF_NATIVE_ENTRY):selector.SelectSelector(selector.SelectSelectorConfig(
                options=[selector.SelectOptionDict(value=e.entry_id,label=e.title) for e in accounts])),
            probatio.Required("takeover_when_ready",default=False):bool
        }))

    async def async_step_new_account(self,user_input=None,legacy=False):
        errors = {}
        placeholders = {}

        if user_input is not None:
            success, response = await self.__async_get_qr_code(
                user_input[CONF_USER_CODE]
            )
            if success:
                return await self.async_step_scan()

            errors["base"] = "login_error"
            placeholders = {
                "msg": response.get(TUYA_RESPONSE_MSG, "Unknown error"),
                "code": response.get(TUYA_RESPONSE_CODE, "0"),
            }
        else:
            user_input = {}

        return self.async_show_form(
            step_id="user" if legacy else "new_account",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_USER_CODE, default=user_input.get(CONF_USER_CODE, "")
                    ): str,
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step scan."""
        if user_input is None:
            return self.async_show_form(
                step_id="scan",
                data_schema=probatio.Schema(
                    {
                        probatio.Optional("QR"): selector.QrCodeSelector(
                            config=selector.QrCodeSelectorConfig(
                                data=f"tuyaSmart--qrLogin?token={self.__qr_code}",
                                scale=5,
                                error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                            )
                        )
                    }
                ),
            )

        ret, info = await self.hass.async_add_executor_job(
            self.__login_control.login_result,
            self.__qr_code,
            TUYA_CLIENT_ID,
            self.__user_code,
        )
        if not ret:
            # Try to get a new QR code on failure
            await self.__async_get_qr_code(self.__user_code)
            return self.async_show_form(
                step_id="scan",
                errors={"base": "login_error"},
                data_schema=probatio.Schema(
                    {
                        probatio.Optional("QR"): selector.QrCodeSelector(
                            config=selector.QrCodeSelectorConfig(
                                data=f"tuyaSmart--qrLogin?token={self.__qr_code}",
                                scale=5,
                                error_correction_level=selector.QrErrorCorrectionLevel.QUARTILE,
                            )
                        )
                    }
                ),
                description_placeholders={
                    "msg": info.get(TUYA_RESPONSE_MSG, "Unknown error"),
                    "code": info.get(TUYA_RESPONSE_CODE, 0),
                },
            )

        entry_data = {
            CONF_USER_CODE: self.__user_code,
            CONF_TOKEN_INFO: {
                "t": info["t"],
                "uid": info["uid"],
                "expire_time": info["expire_time"],
                "access_token": info["access_token"],
                "refresh_token": info["refresh_token"],
            },
            CONF_TERMINAL_ID: info[CONF_TERMINAL_ID],
            CONF_ENDPOINT: info[CONF_ENDPOINT],
        }

        if self.source == SOURCE_REAUTH:
            from .account_ownership import CONF_SHARED_NATIVE_ORIGIN,same_account
            current=self._get_reauth_entry()
            origin=current.data.get(CONF_SHARED_NATIVE_ORIGIN)
            if current.data.get(CONF_NATIVE_ENTRY):
                # Borrowed mode reauth belongs to native. Use ownership menu
                # or reauthenticate native instead of creating two SDKs.
                return self.async_abort(reason="reauth_native_owner")
            if not same_account(current.data,entry_data):
                return self.async_abort(reason="reauth_account_mismatch")
            if origin:
                from .account_ownership import AUTH_FIELDS
                entry_data[CONF_SHARED_NATIVE_ORIGIN]=origin
                native=self.hass.config_entries.async_get_entry(origin)
                if native and native.domain=="tuya" and native.disabled_by is not None and same_account(native.data,entry_data):
                    self.hass.config_entries.async_update_entry(native,data={**native.data,**{k:entry_data[k] for k in AUTH_FIELDS}})
            return self.async_update_reload_and_abort(current,data=entry_data)

        return self.async_create_entry(
            title=info.get("username"),
            data=entry_data,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle initiation of re-authentication with Tuya."""
        if CONF_NATIVE_ENTRY in entry_data:
            return self.async_abort(reason="reauth_native_owner")
        if CONF_USER_CODE in entry_data:
            self.__user_code = entry_data[CONF_USER_CODE]
            return await self.async_step_reauth_confirm()

        return await self.async_step_reauth_user_code()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm re-authentication with Tuya."""
        # The QR code expires in minutes, while a reauth flow can sit untouched
        # for days. Request the code when the user is ready to scan it.
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")

        success, _ = await self.__async_get_qr_code(self.__user_code)
        if success:
            return await self.async_step_scan()

        return await self.async_step_reauth_user_code()

    async def async_step_reauth_user_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle re-authentication with a Tuya."""
        errors = {}
        placeholders = {}

        if user_input is not None:
            success, response = await self.__async_get_qr_code(
                user_input[CONF_USER_CODE]
            )
            if success:
                return await self.async_step_scan()

            errors["base"] = "login_error"
            placeholders = {
                "msg": response.get(TUYA_RESPONSE_MSG, "Unknown error"),
                "code": response.get(TUYA_RESPONSE_CODE, "0"),
            }
        else:
            user_input = {}

        return self.async_show_form(
            step_id="reauth_user_code",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_USER_CODE, default=user_input.get(CONF_USER_CODE, "")
                    ): str,
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    @staticmethod
    def async_get_options_flow(config_entry):
        return HybridOptionsFlow()

    async def __async_get_qr_code(self, user_code: str) -> tuple[bool, dict[str, Any]]:
        """Get the QR code."""
        response = await self.hass.async_add_executor_job(
            self.__login_control.qr_code,
            TUYA_CLIENT_ID,
            TUYA_SCHEMA,
            user_code,
        )
        if success := response.get(TUYA_RESPONSE_SUCCESS, False):
            self.__user_code = user_code
            self.__qr_code = response[TUYA_RESPONSE_RESULT][TUYA_RESPONSE_QR_CODE]
        return success, response

class HybridOptionsFlow(OptionsFlow):
    """Account transport policy and per-device local endpoint overrides."""

    async def async_step_init(self,user_input=None):
        from .account_ownership import CONF_SHARED_NATIVE_ORIGIN
        menu=["general","device"]
        if self.config_entry.data.get(CONF_NATIVE_ENTRY) or self.config_entry.data.get(CONF_SHARED_NATIVE_ORIGIN):
            menu.append("account_ownership")
        return self.async_show_menu(step_id="init",menu_options=menu)

    async def async_step_account_ownership(self,user_input=None):
        return await self._ownership_step(bool(self.config_entry.data.get(CONF_NATIVE_ENTRY)),user_input)

    async def _ownership_step(self,borrowing,user_input=None):
        from .account_ownership import run_ownership_change
        step="take_ownership" if borrowing else "return_ownership"
        errors={}
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"]="ownership_confirm"
            else:
                # Do not reverse direction if a previous request changed the
                # account while the browser was still showing the old form.
                actual=bool(self.config_entry.data.get(CONF_NATIVE_ENTRY))
                running=self.hass.data.get("tuya_hybrid_ownership_transactions",{}).get(self.config_entry.entry_id)
                if actual!=borrowing and not running:
                    return await self.async_step_init()
                success=await run_ownership_change(self.hass,self.config_entry,borrowing)
                if success:return self.async_create_entry(title="",data=dict(self.config_entry.options))
                errors["base"]="ownership_failed"
        return self.async_show_form(step_id=step,errors=errors,data_schema=probatio.Schema({probatio.Required("confirm",default=False):bool}))

    async def async_step_take_ownership(self,user_input=None):
        return await self._ownership_step(True,user_input)

    async def async_step_return_ownership(self,user_input=None):
        return await self._ownership_step(False,user_input)

    async def async_step_general(self,user_input=None):
        options=self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(title="",data={**options,**user_input})
        return self.async_show_form(step_id="general",data_schema=probatio.Schema({
            probatio.Required(CONF_INCLUDE_CLOUD_ONLY,default=options.get(CONF_INCLUDE_CLOUD_ONLY,False)):bool,
            probatio.Required(CONF_CLOUD_FALLBACK,default=options.get(CONF_CLOUD_FALLBACK,True)):bool,
            probatio.Required(CONF_CLOUD_VIDEO,default=options.get(CONF_CLOUD_VIDEO,False)):bool,
            probatio.Required(CONF_OFFLINE_STARTUP,default=options.get(CONF_OFFLINE_STARTUP,True)):bool,
        }))

    async def async_step_device(self,user_input=None):
        if user_input is not None:
            self.device_id=user_input["device_id"]
            raw=self.config_entry.runtime_data.manager.raw
            device=raw.device_map.get(self.device_id)
            if device and device.category in ("sp","cdsxj","dghsxj"):
                return await self.async_step_camera_menu()
            return await self.async_step_local_endpoint()
        runtime=getattr(self.config_entry,"runtime_data",None)
        manager=getattr(runtime,"manager",None)
        raw=getattr(manager,"raw",manager)
        devices=getattr(raw,"device_map",{})
        choices=[selector.SelectOptionDict(value=did,label=str(getattr(d,"name",did))) for did,d in devices.items()]
        if choices:
            choice=selector.SelectSelector(selector.SelectSelectorConfig(options=choices,mode=selector.SelectSelectorMode.DROPDOWN))
        else:choice=str
        return self.async_show_form(step_id="device",data_schema=probatio.Schema({probatio.Required("device_id"):choice}))

    async def async_step_camera_menu(self,user_input=None):
        return self.async_show_menu(step_id="camera_menu",menu_options=["find_onvif","view_onvif_credentials","secure_onvif","local_endpoint"])

    def _known_onvif_host(self):
        runtime=self.config_entry.runtime_data.manager.runtime
        target=runtime.targets.get(self.device_id)
        return target.host if target else (runtime.internal_camera(self.device_id).host if runtime.internal_camera(self.device_id) else self.config_entry.options.get(CONF_DEVICE_OPTIONS,{}).get(self.device_id,{}).get(CONF_LOCAL_HOST,""))

    async def async_step_find_onvif(self,user_input=None):
        from .local_runtime import valid_host
        from .onvif_wizard import matching_cameras,discover_port
        errors={}
        if user_input is not None:
            host=user_input[CONF_LOCAL_HOST].strip()
            known=self.config_entry.runtime_data.manager.runtime.verified_targets.get(self.device_id)
            if valid_host(host) and (known is None or known.host==host):
                self.onvif_host=host
                if self.config_entry.runtime_data.manager.runtime.internal_camera(self.device_id):return await self.async_step_onvif_credentials()
                if matching_cameras(self.hass,host):return await self.async_step_onvif_select()
                self.onvif_port=await discover_port(self.hass,host)
                return await self.async_step_onvif_credentials()
            errors["base"]="invalid_local_endpoint"
        return self.async_show_form(step_id="find_onvif",errors=errors,data_schema=probatio.Schema({
            probatio.Required(CONF_LOCAL_HOST,default=self._known_onvif_host()):str
        }))

    def _finish_internal_onvif(self):
        options=self.config_entry.options;all_devices=dict(options.get(CONF_DEVICE_OPTIONS,{}))
        existing=dict(all_devices.get(self.device_id,{}))
        existing.pop("local_camera_entity",None)
        all_devices[self.device_id]=existing
        return self.async_create_entry(title="",data={**options,CONF_DEVICE_OPTIONS:all_devices})

    async def async_step_onvif_select(self,user_input=None):
        from .onvif_wizard import matching_cameras,bound_entry
        choices=matching_cameras(self.hass,self.onvif_host)
        errors={}
        if user_input:
            source=user_input["local_camera_entity"]
            native=bound_entry(self.hass,self.onvif_host,source) if source in dict(choices) else None
            if native:
                runtime=self.config_entry.runtime_data.manager.runtime
                # The user confirms an exact existing profile. Authenticate to
                # that device directly and prove a real image before replacing
                # the working native source. Never modify the native entry.
                data=native.data
                if await runtime.configure_internal_onvif(self.device_id,self.onvif_host,int(data.get("port",80)),data.get("username",""),data.get("password",""),verify_image=True):
                    return self._finish_internal_onvif()
            errors["base"]="onvif_unavailable"
        if not choices:return await self.async_step_onvif_credentials()
        opts=[selector.SelectOptionDict(value=k,label=v) for k,v in choices]
        field=probatio.Required("local_camera_entity",default=choices[0][0]) if len(choices)==1 else probatio.Required("local_camera_entity")
        return self.async_show_form(step_id="onvif_select",errors=errors,data_schema=probatio.Schema({
            field:selector.SelectSelector(selector.SelectSelectorConfig(options=opts,mode=selector.SelectSelectorMode.DROPDOWN))
        }))

    async def async_step_onvif_credentials(self,user_input=None):
        runtime=self.config_entry.runtime_data.manager.runtime
        existing=runtime.internal_camera(self.device_id)
        errors={}
        if user_input is not None:
            if await runtime.configure_internal_onvif(self.device_id,self.onvif_host,int(user_input["port"]),user_input.get("username",""),user_input.get("password","")):
                return self._finish_internal_onvif()
            errors["base"]="onvif_setup_failed"
        return self.async_show_form(step_id="onvif_credentials",errors=errors,data_schema=probatio.Schema({
            probatio.Required("port",default=existing.port if existing else getattr(self,"onvif_port",80)):int,
            probatio.Optional("username",default=existing.username if existing else "admin"):str,
            probatio.Optional(probatio.Secret("password"),default=existing.password if existing else ""):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
        }))

    async def async_step_view_onvif_credentials(self,user_input=None):
        """Admin-only, explicit view/copy of the exact matching native entry."""
        from .onvif_wizard import bound_entry,generate_password
        host=self._known_onvif_host()
        source=self.config_entry.options.get(CONF_DEVICE_OPTIONS,{}).get(self.device_id,{}).get("local_camera_entity")
        native=bound_entry(self.hass,host,source)
        if user_input is not None:return await self.async_step_camera_menu()
        internal=self.config_entry.runtime_data.manager.runtime.internal_camera(self.device_id)
        if internal or native:
            return self.async_show_form(step_id="view_onvif_credentials",data_schema=probatio.Schema({
                probatio.Optional("username",default=internal.username if internal else native.data.get("username","")):str,
                probatio.Optional(probatio.Secret("password"),default=internal.password if internal else native.data.get("password","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
            }))
        # No password is known/retrievable for an unconfigured camera. Give
        # the admin an actual random default to set on their camera.
        return self.async_show_form(step_id="generate_onvif_password",data_schema=probatio.Schema({
            probatio.Optional(probatio.Secret("password"),default=generate_password()):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
        }))

    async def async_step_generate_onvif_password(self,user_input=None):
        return await self.async_step_camera_menu()

    async def async_step_secure_onvif(self,user_input=None):
        from .onvif_wizard import bound_entry,generate_password
        from .onvif_provision import PasswordOutcome
        runtime=self.config_entry.runtime_data.manager.runtime
        sess=runtime.sessions.get(self.device_id)
        host=self._known_onvif_host()
        if not sess or not sess.onvif_provisioning_available():
            return self.async_show_form(step_id="secure_onvif_unavailable")
        existing=self.config_entry.options.get(CONF_DEVICE_OPTIONS,{}).get(self.device_id,{}).get("local_camera_entity")
        native=bound_entry(self.hass,host,existing)
        internal=runtime.internal_camera(self.device_id)
        if not hasattr(self,"generated_new_password"):self.generated_new_password=generate_password()
        errors={}
        if user_input is not None:
            if not user_input.get("confirm"):errors["base"]="secure_confirm"
            else:
                new=user_input.get("new_password","")
                try:outcome=await sess.provision_onvif(user_input.get("current_password",""),new)
                except ValueError:errors["base"]="invalid_password";outcome=None
                if outcome==PasswordOutcome.CHANGED:
                    self.onvif_host=host
                    port=int(user_input["port"])
                    username=user_input.get("username","admin")
                    if await runtime.configure_internal_onvif(self.device_id,host,port,username,new):
                        return self._finish_internal_onvif()
                    # Password changed per camera report. Do not rotate again
                    # on failure; the saved new credential can be used to
                    # complete native setup/reconfigure.
                    return self.async_show_form(step_id="secure_onvif_reconnect")
                elif outcome is not None:
                    if sess.onvif_rollback_verified is False:
                        return self.async_show_form(step_id="secure_onvif_check_disabled")
                    errors["base"]={
                        PasswordOutcome.INVALID_CURRENT:"onvif_old_password",
                        PasswordOutcome.INVALID_FORMAT:"invalid_password",
                        PasswordOutcome.REJECTED:"onvif_rotate_failed",
                        PasswordOutcome.UNKNOWN:"onvif_rotate_unknown",
                    }[outcome]
                    if outcome==PasswordOutcome.UNKNOWN:
                        return self.async_show_form(step_id="secure_onvif_unknown")
        return self.async_show_form(step_id="secure_onvif",errors=errors,data_schema=probatio.Schema({
            probatio.Optional("username",default=internal.username if internal else (native.data.get("username","admin") if native else "admin")):str,
            probatio.Required("port",default=internal.port if internal else (int(native.data.get("port",80)) if native else 80)):int,
            probatio.Optional(probatio.Secret("current_password"),default=internal.password if internal else (native.data.get("password","") if native else "")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            probatio.Required(probatio.Secret("new_password"),default=self.generated_new_password):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
            probatio.Required("confirm",default=False):bool
        }))

    async def async_step_secure_onvif_unavailable(self,user_input=None):
        return await self.async_step_camera_menu()

    async def async_step_secure_onvif_reconnect(self,user_input=None):
        return await self.async_step_camera_menu()

    async def async_step_secure_onvif_unknown(self,user_input=None):
        return await self.async_step_camera_menu()

    async def async_step_secure_onvif_check_disabled(self,user_input=None):
        return await self.async_step_camera_menu()

    async def async_step_local_endpoint(self,user_input=None):
        options=self.config_entry.options
        device_options=dict(options.get(CONF_DEVICE_OPTIONS,{}))
        existing=device_options.get(self.device_id,{})
        errors={}
        if user_input is not None:
            host=user_input.get(CONF_LOCAL_HOST,"").strip()
            protocol=user_input.get(CONF_PROTOCOL,"3.3")
            mode=user_input.get(CONF_MODE,"local_first")
            stream=user_input.get("local_stream","").strip()
            camera=user_input.get("local_camera_entity","").strip()
            reserve=bool(user_input.get(CONF_RESERVE_LOCAL,False))
            if reserve:mode="local_only"
            from urllib.parse import urlsplit
            try:
                if host:Target(host,protocol)
                if stream:
                    u=urlsplit(stream)
                    from .local_runtime import valid_host
                    if u.scheme not in ("rtsp","rtsps") or not valid_host(u.hostname):
                        raise ValueError("invalid private RTSP URL")
                if camera:
                    from homeassistant.helpers import entity_registry as er
                    e=er.async_get(self.hass).async_get(camera)
                    if e is None or e.platform!="onvif" or not camera.startswith("camera."):raise ValueError("Not an ONVIF camera")
                if mode not in ("local_first","local_only","cloud_only"):raise ValueError("Invalid mode")
            except (ValueError,TypeError):
                errors["base"]="invalid_local_endpoint"
            else:
                runtime=self.config_entry.runtime_data.manager.runtime
                device=runtime.manager.device_map.get(self.device_id)
                if reserve and (not device or not runtime.local_capable(device)):
                    errors["base"]="reserve_local_unavailable"
                elif not await runtime.unignore(self.device_id):
                    errors["base"]="restore_local_failed"
                else:
                    if host:runtime.targets[self.device_id]=Target(host,protocol)
                    device_options[self.device_id]={**existing,CONF_LOCAL_HOST:host,CONF_PROTOCOL:protocol,CONF_MODE:mode,CONF_RESERVE_LOCAL:reserve,"local_stream":stream,"local_camera_entity":camera}
                    return self.async_create_entry(title="",data={**options,CONF_DEVICE_OPTIONS:device_options})
        defaults=dict(user_input or existing)
        target=self.config_entry.runtime_data.manager.runtime.targets.get(self.device_id)
        if target and not defaults.get(CONF_LOCAL_HOST):
            defaults[CONF_LOCAL_HOST]=target.host
            defaults[CONF_PROTOCOL]=target.protocol
        return self.async_show_form(step_id="local_endpoint",errors=errors,data_schema=probatio.Schema({
            probatio.Optional(CONF_LOCAL_HOST,default=defaults.get(CONF_LOCAL_HOST,"")):str,
            probatio.Required(CONF_PROTOCOL,default=defaults.get(CONF_PROTOCOL,"3.3")):selector.SelectSelector(selector.SelectSelectorConfig(options=sorted(ALLOWED_PROTOCOLS))),
            probatio.Required(CONF_MODE,default=defaults.get(CONF_MODE,"local_first")):selector.SelectSelector(selector.SelectSelectorConfig(options=["local_first","local_only","cloud_only"])),
            probatio.Optional(CONF_RESERVE_LOCAL,default=defaults.get(CONF_RESERVE_LOCAL,False)):bool,
            probatio.Optional("local_camera_entity",default=defaults.get("local_camera_entity","")):str,
            probatio.Optional("local_stream",default=defaults.get("local_stream","")):selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)),
        }))
