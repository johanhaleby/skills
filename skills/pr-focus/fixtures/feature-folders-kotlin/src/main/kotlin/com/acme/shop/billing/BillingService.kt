package com.acme.shop.billing

import com.acme.shop.shipping.Shipment

class BillingService {
    fun invoiceFor(shipment: Shipment): Invoice = Invoice(shipment.id, 100)
}
