#pragma once

// This file is intentionally empty in the standard project.
// After learning remotes, use the web button "Download factory_profiles.h",
// replace this file, and flash another ESP32. The learned profiles will then
// be copied into LittleFS automatically on first boot after that firmware flash.

#define FACTORY_DATA_AVAILABLE 0
#define FACTORY_DATA_ID "EMPTY"

static const char* const FACTORY_PROFILE_NAMES_B64[8] = {
    "0J/Rg9C70YzRgiAx", "0J/Rg9C70YzRgiAy", "0J/Rg9C70YzRgiAz", "0J/Rg9C70YzRgiA0",
    "0J/Rg9C70YzRgiA1", "0J/Rg9C70YzRgiA2", "0J/Rg9C70YzRgiA3", "0J/Rg9C70YzRgiA4"
};

static const char* const FACTORY_COMMANDS_B64[8][4] = {
    {"", "", "", ""},
    {"", "", "", ""},
    {"", "", "", ""},
    {"", "", "", ""},
    {"", "", "", ""},
    {"", "", "", ""},
    {"", "", "", ""},
    {"", "", "", ""}
};
