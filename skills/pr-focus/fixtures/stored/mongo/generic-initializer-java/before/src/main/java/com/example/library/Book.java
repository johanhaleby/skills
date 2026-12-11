package com.example.library;

import org.springframework.data.annotation.Id;
import org.springframework.data.mongodb.core.mapping.Document;
import java.util.HashMap;
import java.util.Map;

@Document("books")
public class Book {
    @Id private String id;
    private Map<String,Integer> counts = new HashMap<String, Integer>();
}
