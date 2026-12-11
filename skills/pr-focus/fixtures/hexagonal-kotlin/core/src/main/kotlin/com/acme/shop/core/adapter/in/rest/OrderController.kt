package com.acme.shop.core.adapter.`in`.rest

import com.acme.shop.core.application.PlaceOrderService
import com.acme.shop.core.domain.Order

class OrderController(private val placeOrderService: PlaceOrderService) {
    fun post(order: Order) = placeOrderService.place(order)
}
