#include "ControllerWifiService.h"

#include <ESPmDNS.h>

constexpr char ControllerWifiService::AP_SSID[];
constexpr char ControllerWifiService::AP_PASSWORD[];

void ControllerWifiService::startAccessPoint() {
    if (!radioEnabled_) return;
    WiFi.mode(WIFI_AP_STA);
    WiFi.softAPConfig(
        IPAddress(192, 168, 4, 1),
        IPAddress(192, 168, 4, 1),
        IPAddress(255, 255, 255, 0));
    accessPointEnabled_ = WiFi.softAP(AP_SSID, AP_PASSWORD);
    lastApClientMs_ = millis();
    server_.begin();
    server_.setNoDelay(true);
}

void ControllerWifiService::startStationSearch() {
    if (!radioEnabled_) return;
    if (savedSsid_.isEmpty()) {
        stationSearchActive_ = false;
        stationSearchTimedOut_ = true;
        return;
    }
    if (accessPointEnabled_) WiFi.mode(WIFI_AP_STA);
    else WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(false);
    WiFi.disconnect(false, false);
    delay(20);
    if (savedPassword_.isEmpty()) WiFi.begin(savedSsid_.c_str());
    else WiFi.begin(savedSsid_.c_str(), savedPassword_.c_str());
    startupStartedMs_ = millis();
    stationSearchActive_ = true;
    stationSearchTimedOut_ = false;
    stationConnectedOnce_ = false;
}

void ControllerWifiService::begin() {
    preferences_.begin("controller_wifi", false);
    savedSsid_ = preferences_.getString("ssid", "");
    savedPassword_ = preferences_.getString("password", "");

    WiFi.persistent(false);
    WiFi.setSleep(false);
    WiFi.setHostname("esp32-blinds");
    startupStartedMs_ = millis();
    radioEnabled_ = true;
    controlClientConnectedOnce_ = false;
    clientWasConnected_ = false;
    lastControlActivityMs_ = startupStartedMs_;
    shutdownRequestedAtMs_ = 0;
    startAccessPoint();
    if (!savedSsid_.isEmpty()) startStationSearch();
    else stationSearchTimedOut_ = true;

    server_.begin();
    server_.setNoDelay(true);
}

void ControllerWifiService::stopAccessPoint() {
    if (!accessPointEnabled_) return;
    WiFi.softAPdisconnect(false);
    accessPointEnabled_ = false;
    if (WiFi.status() == WL_CONNECTED || stationSearchActive_) WiFi.mode(WIFI_STA);
    else WiFi.mode(WIFI_OFF);
}

void ControllerWifiService::turnWifiOff() {
    streamEnabled_ = false;
    justConnected_ = false;
    if (client_) client_.stop();
    server_.end();
    if (mdnsStarted_) {
        MDNS.end();
        mdnsStarted_ = false;
    }
    WiFi.setAutoReconnect(false);
    WiFi.softAPdisconnect(true);
    WiFi.disconnect(true, false);
    WiFi.mode(WIFI_OFF);
    accessPointEnabled_ = false;
    stationSearchActive_ = false;
    stationSearchTimedOut_ = true;
    radioEnabled_ = false;
    clientWasConnected_ = false;
    shutdownRequestedAtMs_ = 0;
}

void ControllerWifiService::requestModbusOnly() {
    if (!radioEnabled_) return;
    // Give the command acknowledgement time to leave the TCP/USB buffer.
    shutdownRequestedAtMs_ = millis() + 250;
}

void ControllerWifiService::noteControlActivity() {
    if (radioEnabled_) lastControlActivityMs_ = millis();
}

void ControllerWifiService::poll() {
    const uint32_t now = millis();

    if (!radioEnabled_) return;

    if (stationSearchActive_) {
        if (WiFi.status() == WL_CONNECTED) {
            stationSearchActive_ = false;
            stationConnectedOnce_ = true;
            WiFi.setAutoReconnect(true);
            if (!mdnsStarted_) mdnsStarted_ = MDNS.begin("esp32-blinds");
        } else if (now - startupStartedMs_ >= STARTUP_WINDOW_MS) {
            WiFi.disconnect(false, false);
            stationSearchActive_ = false;
            stationSearchTimedOut_ = true;
        }
    }

    if (accessPointEnabled_) {
        const uint8_t stations = WiFi.softAPgetStationNum();
        if (stations > 0) {
            apClientConnectedOnce_ = true;
            lastApClientMs_ = now;
        } else if (!apClientConnectedOnce_ && now - startupStartedMs_ >= STARTUP_WINDOW_MS) {
            stopAccessPoint();
        } else if (apClientConnectedOnce_ && now - lastApClientMs_ >= AP_DISCONNECT_GRACE_MS) {
            stopAccessPoint();
        }
    }

    // Accept a newly queued connection even when the ESP32 TCP stack has not
    // yet noticed that the previous desktop client closed its socket. This is
    // essential when the GUI releases its normal session and immediately
    // reconnects for an OTA transfer.
    WiFiClient candidate = server_.available();
    if (candidate) {
        if (client_) client_.stop();
        client_ = candidate;
        client_.setNoDelay(true);
        client_.setTimeout(4000);
        streamEnabled_ = false;
        justConnected_ = true;
        controlClientConnectedOnce_ = true;
        clientWasConnected_ = true;
        lastControlActivityMs_ = now;
    } else if (!client_ || !client_.connected()) {
        if (client_) client_.stop();
        streamEnabled_ = false;
        if (clientWasConnected_) {
            // If the computer is turned off, start a fresh 30-minute grace
            // period from the moment the TCP session actually disappears.
            lastControlActivityMs_ = now;
            clientWasConnected_ = false;
        }
    }

    if (shutdownRequestedAtMs_ != 0 &&
        static_cast<int32_t>(now - shutdownRequestedAtMs_) >= 0) {
        turnWifiOff();
        return;
    }

    // Both AP and station are commissioning paths. If no application opens
    // TCP port 3333 during the first minute, shut the complete Wi-Fi radio
    // down and leave the controller in deterministic Modbus-only operation.
    if (!controlClientConnectedOnce_ && now - startupStartedMs_ >= STARTUP_WINDOW_MS) {
        turnWifiOff();
        return;
    }

    // Once commissioning has been used at least once, do not keep the radio
    // powered indefinitely. Heartbeats/status polling deliberately do not
    // refresh this timestamp; only real user operations do.
    if (controlClientConnectedOnce_ && now - lastControlActivityMs_ >= CONTROL_IDLE_TIMEOUT_MS) {
        turnWifiOff();
    }
}

void ControllerWifiService::configure(const String& ssid, const String& password) {
    savedSsid_ = ssid;
    savedPassword_ = password;
    preferences_.putString("ssid", savedSsid_);
    preferences_.putString("password", savedPassword_);
    if (!radioEnabled_) return;
    if (!accessPointEnabled_) startAccessPoint();
    startStationSearch();
}

void ControllerWifiService::clearCredentials() {
    savedSsid_ = "";
    savedPassword_ = "";
    preferences_.remove("ssid");
    preferences_.remove("password");
    WiFi.setAutoReconnect(false);
    WiFi.disconnect(false, false);
    stationSearchActive_ = false;
    stationSearchTimedOut_ = true;
}

bool ControllerWifiService::takeJustConnected() {
    const bool value = justConnected_;
    justConnected_ = false;
    return value;
}

void ControllerWifiService::writeStatus(
    Print& output,
    bool usbAppConnected,
    const char* requestTransport) {
    const bool connected = radioEnabled_ && WiFi.status() == WL_CONNECTED;
    uint32_t idleLeftSeconds = 0;
    if (radioEnabled_ && controlClientConnectedOnce_) {
        const uint32_t elapsed = millis() - lastControlActivityMs_;
        if (elapsed < CONTROL_IDLE_TIMEOUT_MS) {
            idleLeftSeconds = (CONTROL_IDLE_TIMEOUT_MS - elapsed + 999UL) / 1000UL;
        }
    }
    output.printf(
        "@NETSTATUS,DEVICE=ONLINE,REQUEST=%s,USB_APP=%s,TCP_APP=%s,"
        "STA=%s,SSID=%s,IP=%s,RSSI=%d,SEARCH=%s,AP=%s,APIP=%s,"
        "APCLIENTS=%u,TCP=%u,STREAM=%s,WORKMODE=%s,WIFI_RADIO=%s,IDLE_LEFT=%lu\n",
        requestTransport,
        usbAppConnected ? "CONNECTED" : "DISCONNECTED",
        hasClient() ? "CONNECTED" : "DISCONNECTED",
        connected ? "CONNECTED" : "DISCONNECTED",
        connected ? WiFi.SSID().c_str() : savedSsid_.c_str(),
        connected ? WiFi.localIP().toString().c_str() : "0.0.0.0",
        connected ? WiFi.RSSI() : 0,
        stationSearchActive_ ? "ACTIVE" : (stationSearchTimedOut_ ? "TIMEOUT" : "IDLE"),
        accessPointEnabled_ ? "ON" : "OFF",
        accessPointEnabled_ ? WiFi.softAPIP().toString().c_str() : "0.0.0.0",
        accessPointEnabled_ ? WiFi.softAPgetStationNum() : 0,
        TCP_PORT,
        streamEnabled_ ? "ON" : "OFF",
        radioEnabled_ ? "COMMISSIONING" : "MODBUS_ONLY",
        radioEnabled_ ? "ON" : "OFF",
        static_cast<unsigned long>(idleLeftSeconds));
}
