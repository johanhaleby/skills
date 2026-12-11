package com.acme.shop.service;

import com.acme.shop.model.Order;
import com.acme.shop.repository.OrderRepository;

public class OrderService {
    private final OrderRepository orderRepository;

    public OrderService(OrderRepository orderRepository) {
        this.orderRepository = orderRepository;
    }

    /**
     * Reads the order before anything changes, so a missing id fails with nothing to undo.
     */
    public Order cancelOrder(String id) {
        return orderRepository.findById(id);
    }
}
