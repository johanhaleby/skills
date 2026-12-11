package com.example.library;

import org.springframework.data.annotation.Id;
import org.springframework.data.mongodb.core.mapping.Document;

@Document("books")
public class Book {
    @Id private String id;
    private String genre;
    
    Object parsed() {
        return Enum.valueOf(Genre.class, genre);
    }
}
