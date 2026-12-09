package com.acme;

import com.acme.model.User;
import com.acme.service.UserService;

public class UserServiceTest {
    @Test
    public void testFindUser() {
        UserService svc = new UserService();
        User u = svc.find("123");
    }
}
