package com.acme;

import com.acme.web.UserController;

public class AppMain {
    public static void main(String[] args) {
        UserController controller = new UserController();
        controller.getUser("42");
    }
}
