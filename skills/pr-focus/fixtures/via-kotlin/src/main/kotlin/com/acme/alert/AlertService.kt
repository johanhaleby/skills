package com.acme.alert

class AlertService(private val notifier: Notifier) {
    fun raise(text: String) = notifier.notify(text)
}

class AlertFailedException(message: String) : RuntimeException(message)
