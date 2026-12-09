package com.acme.service;

public class BaseService {
    protected String normalize(String raw) {
        if (raw == null) {
            return "";
        }
        return raw.trim();
    }
}
