#pragma once

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClient.h>
#include <WiFiServer.h>
#include <Preferences.h>

class ControllerWifiService {
public:
    static constexpr uint16_t TCP_PORT = 3333;
    static constexpr uint32_t STARTUP_WINDOW_MS = 60000;
    static constexpr uint32_t CONTROL_IDLE_TIMEOUT_MS = 30UL * 60UL * 1000UL;

    void begin();
    void poll();
    void configure(const String& ssid, const String& password);
    void clearCredentials();
    void requestModbusOnly();
    void noteControlActivity();
    void writeStatus(
        Print& output,
        bool usbAppConnected = false,
        const char* requestTransport = "NONE");

    WiFiClient& client() { return client_; }
    bool hasClient() { return client_.connected(); }
    bool takeJustConnected();
    bool streamEnabled() const { return streamEnabled_; }
    void setStreamEnabled(bool enabled) { streamEnabled_ = enabled; }

    bool stationConnected() const { return WiFi.status() == WL_CONNECTED; }
    bool accessPointEnabled() const { return accessPointEnabled_; }
    bool stationSearchTimedOut() const { return stationSearchTimedOut_; }
    bool radioEnabled() const { return radioEnabled_; }
    bool modbusOnly() const { return !radioEnabled_; }
    String savedSsid() const { return savedSsid_; }

private:
    static constexpr char AP_SSID[] = "ESP32-Blinds-433";
    static constexpr char AP_PASSWORD[] = "87654321";
    static constexpr uint32_t AP_DISCONNECT_GRACE_MS = 300000;

    void startAccessPoint();
    void startStationSearch();
    void stopAccessPoint();
    void turnWifiOff();

    Preferences preferences_;
    WiFiServer server_{TCP_PORT};
    WiFiClient client_;
    String savedSsid_;
    String savedPassword_;
    uint32_t startupStartedMs_ = 0;
    uint32_t lastApClientMs_ = 0;
    bool accessPointEnabled_ = false;
    bool apClientConnectedOnce_ = false;
    bool stationSearchActive_ = false;
    bool stationSearchTimedOut_ = false;
    bool stationConnectedOnce_ = false;
    bool mdnsStarted_ = false;
    bool justConnected_ = false;
    bool streamEnabled_ = false;
    bool radioEnabled_ = true;
    bool controlClientConnectedOnce_ = false;
    bool clientWasConnected_ = false;
    uint32_t lastControlActivityMs_ = 0;
    uint32_t shutdownRequestedAtMs_ = 0;
};
