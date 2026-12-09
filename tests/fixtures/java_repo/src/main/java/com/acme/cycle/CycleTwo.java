package com.acme.cycle;

import com.acme.cycle.CycleOne;

public class CycleTwo {
    public String pong() {
        return CycleOne.class.getSimpleName();
    }
}
