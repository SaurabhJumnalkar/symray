package com.acme.service;

import com.acme.model.User;
import java.util.List;
import java.util.Map;

/** Service handling user lookup and batch operations. */
public class UserService extends BaseService implements Repository {
    private final String prefix;

    public UserService() {
        this.prefix = "u";
    }

    public UserService(String prefix) {
        this.prefix = prefix;
    }

    @Override
    public User find(String id) {
        String clean = normalize(id);
        return new User(prefix + "-" + clean, clean);
    }

    public User find(String id, boolean active) {
        if (!active) {
            return null;
        }
        return find(id);
    }

    public int batch(Map<String, List<Integer>> weights, String... tags) {
        int sum = 0;
        if (weights != null && tags.length > 0) {
            for (String tag : tags) {
                if (tag != null || weights.containsKey(tag)) {
                    sum += 1;
                }
            }
        }
        return sum;
    }

    public int batch(String singleTag) {
        return singleTag == null ? 0 : 1;
    }

    public int scoreUser(User u, int level) {
        int score = 0;
        if (u != null && level > 0) {
            for (int i = 0; i < level; i++) {
                if (i % 2 == 0 || level > 5) {
                    score += i > 3 ? 2 : 1;
                } else {
                    switch (i) {
                        case 1:
                            score += 1;
                            break;
                        case 3:
                            score += 3;
                            break;
                        default:
                            score += 0;
                    }
                }
            }
        }
        try {
            return score;
        } catch (RuntimeException ex) {
            return -1;
        }
    }

    private void deadHelper() {
    }
}
