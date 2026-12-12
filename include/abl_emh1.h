#ifndef ABL_EMH1_H
    #define ABL_EMH1_H
    #include <atomic>
    #include <cstddef>
    #include <cstdint>
    #include <mutex>
    #include <string>
    #include <esp_err.h>

    // ABL eMH1 (charge controller EVCC2/3) on RS485 with Modbus ASCII,
    // 38400 8E1. The eMH1 answers with '>' instead of ':', which esp-modbus
    // drops, so this is a small master of its own. See docs/abl-emh1.md.
    //
    // A task polls the box and keeps the last answer of every known block.
    // Steps 4 and 5: phase switching with wiring variant B (one contactor K1
    // on L2/L3, driven by the 3p relay, feedback on the 3p input) and the
    // virtual register 0x0036 for evcc (read: phases, write 1 or 3: switch).
    // Step 2 of docs/abl-emh1-design.md: an ASCII over TCP bridge on port 502
    // for evcc's abl driver (modbus: rs485tcpip). Reads of known blocks are
    // answered from the cache, other frames are forwarded to the box.
    class AblEmh1 {
        public:
            void begin(uint8_t deviceId, uint32_t switchDelayMs);
            bool started() const { return _started; }
            void setSwitchDelay(uint32_t ms) { _switchDelayMs = ms; }
            // source: SwitchSource (event_log.h)
            void requestPhases(uint8_t phases, uint8_t source);
            // Stop charging, then restart (OTA, web page); returns at once.
            void requestRestart() { _restartRequested = true; }
            std::string switchText();
            std::string evccWatchdogText();
            std::string contactorText();
            std::string faultText();
            bool isCharging();   // state C2/C3/C4 from the cache (update page)

            // Status page texts
            std::string statusText();
            std::string infoText();
            std::string stateText();
            std::string currentsText();
            std::string powerText();       // estimated, 230 V per phase
            std::string icmaxText();
            std::string cpText();
            std::string flagsText();
            uint32_t messages() const { return _messages; }
            uint32_t errors() const { return _errors; }
            std::string bridgeText();
            uint32_t bridgeMessages() const { return _bridgeMessages; }
            uint32_t bridgeErrors() const { return _bridgeErrors; }

            // One read of an exact block (count must match the box's block
            // size). payload gets the data bytes after the byte count.
            esp_err_t read(uint16_t reg, uint16_t count, uint8_t *payload, size_t capacity, size_t &length);

        private:
            struct Block {
                uint16_t reg;
                uint16_t count;
                uint8_t data[16];
                size_t length;
                uint32_t atMs;   // 0 = never read
            };
            enum BlockIndex { B_FIRMWARE, B_MODBUS, B_FLAGS, B_LIMITS, B_CP, B_STATUS, B_SERIAL, B_COUNT };

            static void taskEntry(void *arg);
            void bridgeTask();
            void handleClient(int fd, uint32_t addr);
            // The answer line for one request line, empty for no answer.
            // valid: a well-formed frame for our device ID (feeds the evcc watchdog)
            static bool answerMatches(const uint8_t *request, size_t requestLength, const uint8_t *answer,
                                      size_t length);
            std::string handleLine(const char *line, size_t length, bool &valid);
            bool cachedRead(uint16_t reg, uint16_t count, uint8_t *data, size_t &length);
            bool cachedReadRaw(uint16_t reg, uint16_t count, uint8_t *data, size_t &length);
            // countResult false: a forwarded read of an unknown register, where
            // no answer is normal and must not count as a bus error or outage.
            esp_err_t exchange(const uint8_t *pdu, size_t pduLength, uint8_t *answer, size_t capacity,
                               size_t &length, bool countResult = true);
            void task();
            void switchStep();
            void checkEvccWatchdog();
            void checkIcmax();
            void bootStop();
            void startSwitch();
            void enterFault(uint16_t code, const char *text);
            bool writeReg(uint16_t reg, uint16_t value);
            bool chargingNow();   // from the cached status block
            int icmaxShown();     // word 3 of 0x000F, -1 if not fresh
            bool fixIcmaxOff(uint32_t now);
            bool writeE0(uint32_t now);        // E0E0, sets _e0Wanted  // re-write 03E8 if the box shows another value
            uint8_t outletState();
            bool feedbackOn();
            void setContactor(bool on);
            void poll(BlockIndex index);
            esp_err_t transact(const uint8_t *pdu, size_t pduLength, uint8_t *answer, size_t capacity,
                               size_t &length);
            bool block(BlockIndex index, Block &out);
            void noteResult(bool ok);

            uint8_t _deviceId = 1;
            bool _started = false;
            std::mutex _busMutex;     // one transaction at a time on RS485
            std::mutex _dataMutex;    // _blocks and the status counters
            Block _blocks[B_COUNT] = {
                {0x0001, 2, {}, 0, 0},
                {0x0003, 1, {}, 0, 0},
                {0x0006, 2, {}, 0, 0},
                {0x000F, 5, {}, 0, 0},
                {0x0015, 5, {}, 0, 0},
                {0x002E, 5, {}, 0, 0},
                {0x0050, 8, {}, 0, 0},
            };
            std::atomic<uint32_t> _messages{0};
            std::atomic<uint32_t> _errors{0};
            uint32_t _lastTrafficMs = 0;   // bus thread only
            uint32_t _lastAnswerMs = 0;
            uint32_t _errorsWindow[60] = {};  // errors per second, last minute
            uint32_t _requestsWindow[60] = {};
            uint32_t _windowSecond = 0;
            uint32_t _outages = 0;
            std::atomic<bool> _silent{true};     // also read by the web page
            std::atomic<uint32_t> _bridgeMessages{0};
            std::atomic<uint32_t> _bridgeErrors{0};   // requests left unanswered
            std::atomic<uint32_t> _bridgeClients{0};
            std::atomic<uint32_t> _lastClientAddr{0};
            std::atomic<uint32_t> _lastRequestMs{0};

            // phase switch (switch task only, unless atomic)
            enum class Sw : uint8_t { Running, Stopping, Locking, Switching, Delay, Releasing, Fault, Restarting };
            std::atomic<Sw> _sw{Sw::Running};
            std::atomic<uint8_t> _target{1};      // requested by evcc or the web page
            std::atomic<uint8_t> _targetSource{0};
            std::atomic<uint8_t> _phases{1};      // K1 off = 1p, on = 3p
            std::atomic<uint16_t> _evccIcmax{0x03E8};  // last Icmax evcc wrote
            std::atomic<uint32_t> _evccIcmaxAtMs{0};    // when evcc last wrote Icmax (bridge)
            uint32_t _lastForwardMs = 0;           // bridge: last read forwarded to the box (_dataMutex)
            std::atomic<bool> _evccIcmaxKnown{false};
            std::atomic<bool> _restartRequested{false};
            std::atomic<uint32_t> _switchDelayMs{30000};
            std::atomic<uint16_t> _faultCode{0};
            std::atomic<uint32_t> _switchCount{0};
            std::atomic<uint32_t> _lastSwitchMs{0};      // duration of the last switch
            std::atomic<uint32_t> _lastSwitchAtMs{0};
            std::atomic<uint32_t> _delayEndMs{0};        // end of the switch delay, for the web page countdown
            uint8_t _swFrom = 1, _swTo = 1, _swSource = 0;
            uint32_t _swStartMs = 0, _stepSinceMs = 0, _zeroSinceMs = 0, _feedbackSinceMs = 0;
            uint32_t _mismatchSinceMs = 0;
            uint8_t _stateBeforeSwitch = 0xA1;   // shown to evcc while switching
            // after a switch with a car: until then a passing A1 (box releasing,
            // car not seen again yet) is shown to evcc as _stateBeforeSwitch
            std::atomic<uint32_t> _settleUntilMs{0};
            // 0 = no settle window; the task sets it back to 0 once it has
            // passed, so the signed compare never meets an old value again
            // (it would turn true after 2^31 ms, about 24.8 days)
            bool settling(uint32_t now) const
            {
              const uint32_t until = _settleUntilMs.load();
              return until != 0 && (int32_t)(until - now) > 0;
            }
            char _faultText[64] = {};

            // evcc watchdog: no request for this long sets Icmax 03E8
            uint32_t _evccTimeoutMs = 60000;
            uint32_t _bootMs = 0;
            std::atomic<bool> _evccTimedOut{false};  // written by the switch task, read by the web page
            uint32_t _evccTimedOutAtMs = 0;
            std::atomic<uint32_t> _evccTimeouts{0};
            bool _stopE0Written = false;       // restart/fault: E0 only after the current is 0
            std::atomic<uint32_t> _icmaxRestores{0};
            bool _bootStopDone = false;        // switch task only
            std::atomic<uint32_t> _lastCMs{0};  // status last seen in C (boxes without meter)
            bool _e0Wanted = false;            // switch task: E0 set by a switch/fault/restart
            uint32_t _e0SinceMs = 0;           // Locking: E0 seen since
            uint32_t _lastFixMs = 0;           // rate limit for corrective writes
            uint32_t _e0WrittenMs = 0;         // switch task: last E0E0 written
            uint32_t _delayWriteFailSinceMs = 0;
    };

#endif /* ABL_EMH1_H */
