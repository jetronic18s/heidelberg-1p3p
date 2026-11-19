#ifndef CYCLE_COUNTER_H
    #define CYCLE_COUNTER_H
    #include <cstdint>
    #include <string>

    // Contactor wear counters in NVS, kept across power loss: switch-on
    // cycles per contactor and completed phase switches, counted since v1.2.0.
    // NVS spreads the writes over its pages, so one write per cycle is fine.
    void cycleCounterInit(); // after nvs_flash_init()
    void cycleCounterContactorOn(uint8_t phases);
    void cycleCounterPhaseSwitch();
    std::string cycleCounterText();

    // Start values for boxes that switched before the counters existed: added
    // to the counted values on the status page; the counters stay untouched.
    struct CycleBase {
        uint32_t on1p = 0, on3p = 0, switches = 0;
    };
    static constexpr uint32_t CYCLE_BASE_MAX = 10000000;
    CycleBase cycleCounterBase();
    bool cycleCounterSetBase(const CycleBase &base); // false if not stored
#endif /* CYCLE_COUNTER_H */
