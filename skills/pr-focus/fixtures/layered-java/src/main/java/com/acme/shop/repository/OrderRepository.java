package com.acme.shop.repository;

import com.acme.shop.model.Order;

public interface OrderRepository {
    Order findById(String id);
}
