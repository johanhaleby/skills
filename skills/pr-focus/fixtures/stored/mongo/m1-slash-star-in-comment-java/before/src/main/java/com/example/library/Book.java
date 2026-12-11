package com.example.library;

import org.springframework.data.annotation.Id;
import org.springframework.data.mongodb.core.mapping.Document;

/** Serves /api/* */
@Document("books")
public class Book {
    @Id private String id;
    private String title;
    private String isbn;
}
