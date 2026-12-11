package com.acme.shop.core.architecture

class ArchitectureTest {
    fun `project is based on hexagonal architecture`() {
        HexagonalArchitecture.boundedContext("com.acme.shop.core")
            .withDomainLayer("domain")
            .withAdaptersLayer("adapter", "in", "out")
            .withApplicationLayer("application")
    }
}
