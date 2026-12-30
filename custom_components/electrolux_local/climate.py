from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode, PRESET_NONE
from homeassistant.const import UnitOfTemperature, ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.config_entries import ConfigEntry
from .const import DOMAIN, CONF_HOST, CONF_MODEL, CONF_FROST_PROTECTION
from .electrolux import ElectroluxClimate, HVACMode as EleMode, FanMode as EleFan, supports_heat_8
import binascii
import logging

_LOGGER = logging.getLogger(__name__)

PRESET_FROST_PROTECTION = "frost_protection"

# HA 2026.11 renamed the temperature attributes to native_*, older versions only know the old names
_NATIVE = "_native" if hasattr(ClimateEntity, "native_current_temperature") else ""
_ATTR_CURRENT_TEMP = f"_attr{_NATIVE}_current_temperature"
_ATTR_TARGET_TEMP = f"_attr{_NATIVE}_target_temperature"

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    mac_bytes = binascii.unhexlify(entry.data["mac"])
    async_add_entities([ElectroluxEntity(entry, mac_bytes)], True)

class ElectroluxEntity(ClimateEntity):
    if _NATIVE:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "electrolux"
    # HA 2024.2 to 2024.12 warn without this, TURN_ON/TURN_OFF are declared below
    _enable_turn_on_off_backwards_compatibility = False
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.AUTO, HVACMode.DRY, HVACMode.FAN_ONLY]
    _attr_fan_modes = ["auto", "low", "mid", "high"]
    _attr_preset_modes = None
    _attr_preset_mode = None
    _attr_target_temperature_step = 1
    
    # Map HA <-> Elec
    _HVAC_MAP = {
        HVACMode.AUTO: EleMode.AUTO,
        HVACMode.COOL: EleMode.COOL,
        HVACMode.HEAT: EleMode.HEAT,
        HVACMode.DRY: EleMode.DRY,
        HVACMode.FAN_ONLY: EleMode.FAN,
    }
    _HVAC_MAP_INV = {v: k for k, v in _HVAC_MAP.items()}

    _FAN_MAP = {
        "auto": EleFan.AUTO,
        "low": EleFan.LOW,
        "mid": EleFan.MID,
        "high": EleFan.HIGH,
    }
    _FAN_MAP_INV = {v: k for k, v in _FAN_MAP.items()}

    def __init__(self, entry, mac):
        self._entry = entry
        self._host = entry.data[CONF_HOST]
        self._mac = mac
        self._name = entry.title
        self._attr_unique_id = entry.entry_id
        
        self._device = None
        self._model = entry.data.get(CONF_MODEL)
        self._heat_8_supported = False
        # The option wins, without it the model decides
        if entry.options.get(CONF_FROST_PROTECTION, supports_heat_8(self._model)):
            self._enable_frost_protection()
        self._create_device()

    @property
    def device_info(self) -> DeviceInfo:
        """Register a device, so the entity gets a name."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=self._name,
            manufacturer="Electrolux / AEG",
            model=self._model,
        )

    def _enable_frost_protection(self):
        self._heat_8_supported = True
        self._attr_preset_modes = [PRESET_NONE, PRESET_FROST_PROTECTION]
        self._attr_preset_mode = PRESET_NONE
        self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE

    async def async_update(self):
        await self.hass.async_add_executor_job(self._poll)
        # Remember the model in the config entry, one reply that names it is enough
        if self._model and self._model != self._entry.data.get(CONF_MODEL):
            self.hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, CONF_MODEL: self._model}
            )

    def _create_device(self):
        """Create or recreate the device instance."""
        try:
             _LOGGER.debug("Creating device instance for %s", self._host)
             self._device = ElectroluxClimate((self._host, 80), self._mac)
        except Exception as e:
             _LOGGER.error("Failed to create device instance: %s", e)

    def _poll(self):
        # Blocking call in executor
        if self._device is None:
            self._create_device()
            
        try:
            status = self._device.get_status()
            
            # Power
            is_on = status.get('ac_pwr', 0) == 1
            if not is_on:
                self._attr_hvac_mode = HVACMode.OFF
            else:
                mode_val = status.get('ac_mode')
                try:
                    ele_mode = EleMode(mode_val)
                except ValueError:
                    # Don't guess: report the state as unknown instead of AUTO
                    _LOGGER.debug("Unknown ac_mode %s", mode_val)
                    self._attr_hvac_mode = None
                else:
                    if ele_mode == EleMode.HEAT_8:
                        self._attr_hvac_mode = HVACMode.HEAT
                    else:
                        self._attr_hvac_mode = self._HVAC_MAP_INV.get(ele_mode, HVACMode.AUTO)
                    if self._heat_8_supported:
                        self._attr_preset_mode = (
                            PRESET_FROST_PROTECTION if ele_mode == EleMode.HEAT_8 else PRESET_NONE
                        )

            # Not every reply names the model
            if status.get('modelnumber'):
                self._model = status['modelnumber']
                if (not self._heat_8_supported
                        and CONF_FROST_PROTECTION not in self._entry.options
                        and supports_heat_8(self._model)):
                    self._enable_frost_protection()
            if not is_on and self._heat_8_supported:
                self._attr_preset_mode = PRESET_NONE

            setattr(self, _ATTR_CURRENT_TEMP, status.get('envtemp'))
            setattr(self, _ATTR_TARGET_TEMP, status.get('temp'))
            
            fan_val = status.get('ac_mark')
            try:
                ele_fan = EleFan(fan_val)
                self._attr_fan_mode = self._FAN_MAP_INV.get(ele_fan, "auto")
            except ValueError:
                self._attr_fan_mode = "auto"

            # Swing - Removed
                
        except Exception as e:
            if self._attr_available:
                _LOGGER.warning("Device connection lost: %s. Recreating device instance.", e)
            
            self._attr_available = False
            
            # Recreate device to force fresh socket/session next time
            self._create_device()
            return
            
        self._attr_available = True

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode == HVACMode.OFF:
            await self.hass.async_add_executor_job(self._device.set_power, False)
        else:
            # check if we need to turn on
            if self._attr_hvac_mode == HVACMode.OFF:
                await self.hass.async_add_executor_job(self._device.set_power, True)
            
            ele_mode = self._HVAC_MAP.get(hvac_mode)
            if ele_mode is not None:
                await self.hass.async_add_executor_job(self._device.set_mode, ele_mode)
        self.async_write_ha_state()
        
    async def async_set_preset_mode(self, preset_mode):
        if not self._heat_8_supported:
            return
        # "none" only has to do something when leaving frost protection
        if preset_mode == PRESET_NONE and self._attr_preset_mode != PRESET_FROST_PROTECTION:
            return
        if self._attr_hvac_mode == HVACMode.OFF:
            await self.hass.async_add_executor_job(self._device.set_power, True)
        ele_mode = EleMode.HEAT_8 if preset_mode == PRESET_FROST_PROTECTION else EleMode.HEAT
        await self.hass.async_add_executor_job(self._device.set_mode, ele_mode)
        self._attr_hvac_mode = HVACMode.HEAT
        self._attr_preset_mode = preset_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs):
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp:
            await self.hass.async_add_executor_job(self._device.set_temp, int(temp))
            self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode):
        ele_fan = self._FAN_MAP.get(fan_mode)
        if ele_fan is not None:
             await self.hass.async_add_executor_job(self._device.set_fan, ele_fan)
             self.async_write_ha_state()

    async def async_turn_on(self) -> None:
        """Turn the entity on."""
        await self.hass.async_add_executor_job(self._device.set_power, True)
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        """Turn the entity off."""
        await self.hass.async_add_executor_job(self._device.set_power, False)
        self.async_write_ha_state()
