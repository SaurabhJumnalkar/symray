package com.acme.cycle;

import com.acme.cycle.CycleTwo;

public class CycleOne {
    public String ping() {
        return new CycleTwo().pong();
    }
}
