#ifndef PAGES_H
    #define PAGES_H

    #include <esp_http_server.h>
    #include <string>
    #include "uptime_native.h"
    #include "config.h"
    #include "switch.h"
    #include "abl_emh1.h"
    #include "debug.h"

    void setupPages(PhaseSwitch *phaseSwitch, Config *config);
    // ABL eMH1 mode (model chosen at boot); nullptr in Heidelberg mode.
    void pagesSetAbl(AblEmh1 *abl);
    std::string WiFiQuality(int rssiValue);
    std::string ChargingState(uint16_t state);
    std::string Uptime();
#endif /* PAGES_H */
