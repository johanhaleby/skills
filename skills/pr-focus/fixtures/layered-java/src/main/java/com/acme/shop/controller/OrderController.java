package com.acme.shop.controller;

import com.acme.shop.model.Order;
import com.acme.shop.service.OrderService;

public class OrderController {
    private final OrderService orderService;

    public OrderController(OrderService orderService) {
        this.orderService = orderService;
    }

    @DeleteMapping("/orders/{id}")
    public Order delete(String id) {
        return orderService.cancelOrder(id);
    }
}
