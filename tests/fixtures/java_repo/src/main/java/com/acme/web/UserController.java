package com.acme.web;

import com.acme.model.User;
import com.acme.service.*;

@RestController
public class UserController {
    private final UserService service = new UserService("web");

    @GetMapping("/users")
    public User getUser(String id) {
        return service.find(id, true);
    }
}
