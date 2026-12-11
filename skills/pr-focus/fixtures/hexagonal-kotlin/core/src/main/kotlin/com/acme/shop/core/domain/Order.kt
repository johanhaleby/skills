package com.acme.shop.core.domain

data class Order(val id: String, val total: Int) {
    fun isPaid(): Boolean = total == 0
}
