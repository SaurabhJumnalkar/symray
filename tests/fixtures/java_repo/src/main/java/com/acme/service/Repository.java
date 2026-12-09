package com.acme.service;

import com.acme.model.User;

public interface Repository {
    User find(String id);
}
